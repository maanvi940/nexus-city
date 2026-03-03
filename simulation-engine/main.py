#!/usr/bin/env python3
"""
simulation-engine/main.py
===========================
Core simulation orchestrator for NCR-Nexus.

Flow
----
1. Boot Eclipse SUMO in headless mode (TraCI)
2. Consume "InterventionRequested" Kafka topic
3. For each intervention:
   a. Apply network change via TraCI  (close lane / reduce speed)
   b. Request updated OD matrix from ai-predictor
   c. Inject vehicles into SUMO matching the OD demand
   d. Fast-forward N simulation ticks
   e. Compute top-50 bottleneck edges (bottleneck.py)
   f. Publish GeoJSON to Kafka "TrafficHotspots"
   g. Write same GeoJSON to Redis "hotspots:latest" (TTL 120s)
"""

import json
import logging
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import requests
import traci
import traci.constants as tc
from kafka import KafkaConsumer, KafkaProducer
import redis as redis_lib

from bottleneck import compute_hotspots

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [simulation-engine] %(levelname)s %(message)s",
)
log = logging.getLogger(__name__)

# ─── Environment config ───────────────────────────────────────────────────────
KAFKA_BROKER   = os.getenv("KAFKA_BROKER",   "localhost:9092")
REDIS_URL      = os.getenv("REDIS_URL",      "redis://localhost:6379")
PREDICTOR_URL  = os.getenv("PREDICTOR_URL",  "http://localhost:8001")
SUMO_CFG_PATH  = os.getenv("SUMO_CFG_PATH",  "/data/sim.sumocfg")
SUMO_NET_PATH  = os.getenv("SUMO_NET_PATH",  "/data/noida_gzb.net.xml")

TOPIC_CONSUME  = "InterventionRequested"
TOPIC_PUBLISH  = "TrafficHotspots"
SIM_TICKS      = 300          # number of SUMO ticks per intervention (each tick = 1 s)
HOTSPOT_TTL    = 120          # Redis TTL in seconds

# ─── Redis client ─────────────────────────────────────────────────────────────
_redis_host = REDIS_URL.replace("redis://", "").split(":")[0]
_redis_port = int(REDIS_URL.replace("redis://", "").split(":")[-1]) if ":" in REDIS_URL.replace("redis://", "") else 6379
redis_client = redis_lib.Redis(host=_redis_host, port=_redis_port, decode_responses=True)

# ─── Kafka ────────────────────────────────────────────────────────────────────
def make_consumer() -> KafkaConsumer:
    for attempt in range(10):
        try:
            consumer = KafkaConsumer(
                TOPIC_CONSUME,
                bootstrap_servers=[KAFKA_BROKER],
                group_id="simulation-engine",
                value_deserializer=lambda m: json.loads(m.decode("utf-8")),
                auto_offset_reset="earliest",
                enable_auto_commit=True,
            )
            log.info(f"Kafka consumer connected to {KAFKA_BROKER}")
            return consumer
        except Exception as exc:
            log.warning(f"Kafka not ready (attempt {attempt+1}/10): {exc}")
            time.sleep(5)
    raise RuntimeError("Could not connect to Kafka after 10 attempts")


def make_producer() -> KafkaProducer:
    return KafkaProducer(
        bootstrap_servers=[KAFKA_BROKER],
        value_serializer=lambda v: json.dumps(v).encode("utf-8"),
    )


# ─── SUMO lifecycle ───────────────────────────────────────────────────────────

def start_sumo() -> subprocess.Popen:
    """Launch SUMO in headless server mode and connect TraCI."""
    sumo_cmd = [
        "sumo",
        "--net-file",          SUMO_NET_PATH,
        "--route-files",       "/data/routes.rou.xml",
        "--no-step-log",
        "--no-warnings",
        "--duration-log.disable", "true",
        "--time-to-teleport",  "-1",
        "--collision.action",  "warn",
        "--remote-port",       "8813",
        "--start",
    ]

    # If the SUMO .net.xml doesn't exist yet (first boot before ingest),
    # fall back to a bare minimal config that lets SUMO start
    if not Path(SUMO_NET_PATH).exists():
        log.warning(
            f"SUMO net file not found at {SUMO_NET_PATH}. "
            "Waiting for db-service ingest_network.py to complete …"
        )
        return None

    proc = subprocess.Popen(sumo_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(2)   # give SUMO time to open the TraCI port
    traci.init(port=8813)
    log.info("TraCI connected. SUMO simulation running.")
    return proc


def build_edge_geometry_cache() -> dict:
    """
    Build a dict mapping edge_id → [[lon, lat], ...] coordinate list
    from the TraCI lane shape for quickly constructing GeoJSON without
    repeated costly TraCI calls during sim steps.
    """
    cache = {}
    for edge_id in traci.edge.getIDList():
        try:
            # TraCI lane shape returns (x, y) in SUMO's internal CRS
            # For a real deployment, convert with traci.simulation.convertGeo
            shape = traci.lane.getShape(edge_id + "_0")
            coords = [[round(lon, 6), round(lat, 6)] for lon, lat in shape]
            cache[edge_id] = coords
        except Exception:
            pass
    log.info(f"Edge geometry cache built: {len(cache)} entries")
    return cache


# ─── OD matrix from AI predictor ─────────────────────────────────────────────

def fetch_od_matrix() -> list:
    """Request an Origin–Destination matrix from the ai-predictor service."""
    try:
        resp = requests.post(
            f"{PREDICTOR_URL}/predict/od-matrix",
            json={"time_of_day": _current_hour(), "day_of_week": _current_dow(), "historical_counts": []},
            timeout=10,
        )
        resp.raise_for_status()
        return resp.json().get("od_matrix", [])
    except Exception as exc:
        log.warning(f"AI predictor unavailable ({exc}). Using uniform demand fallback.")
        return []


def _current_hour() -> int:
    import datetime
    return datetime.datetime.now().hour


def _current_dow() -> int:
    import datetime
    return datetime.datetime.now().weekday()


# ─── Vehicle injection from OD matrix ────────────────────────────────────────

def inject_vehicles_from_od(od_matrix: list, all_edges: list):
    """
    Convert OD matrix entries into SUMO route + vehicle definitions.
    Each non-zero OD cell generates a vehicle with a random route
    between the corresponding zone edge clusters.

    In a production system this would use SUMO's duarouter or
    a pre-computed route file generated from the OD matrix.
    Here we inject a proportional number of vehicles on random edges.
    """
    import random
    if not od_matrix or not all_edges:
        return

    total_demand = sum(cell for row in od_matrix for cell in row)
    vehicle_count = min(int(total_demand / 50), 200)   # cap at 200 vehicles per step

    for i in range(vehicle_count):
        vid = f"v_od_{int(time.time())}_{i}"
        src, dst = random.sample(all_edges[:200], 2)   # use first 200 edges as zones
        try:
            traci.route.add(f"route_{vid}", [src, dst])
            traci.vehicle.add(
                vehID=vid,
                routeID=f"route_{vid}",
                typeID="DEFAULT_VEHTYPE",
                depart="now",
            )
        except Exception:
            pass   # route not reachable — skip


# ─── Apply intervention to SUMO network ──────────────────────────────────────

def apply_intervention(intervention: dict, edge_geo_cache: dict):
    """
    Modify the live SUMO simulation based on the intervention command.

    Supported actions:
      close       — disallow all vehicle classes on the edge's lanes
      reduce      — reduce max speed to capacity fraction of posted speed
      restore     — re-allow all vehicle classes, restore original speed
      add-road    — add a new edge to the network (from user-drawn coordinates)
      add-flyover — add an elevated edge (flyover) to the network
      delete-road — fully block edge + remove all vehicles from it
    """
    edge_id = str(intervention.get("edgeId", ""))
    action  = intervention.get("action", "close")
    capacity = float(intervention.get("capacity", 0.0))
    coordinates = intervention.get("coordinates", [])

    # ── New infrastructure actions ────────────────────────────────────
    if action in ("add-road", "add-flyover"):
        log.info(f"  ➕ Adding {'flyover' if action == 'add-flyover' else 'road'}: {edge_id} ({len(coordinates)} points)")

        if len(coordinates) < 2:
            log.warning("  Cannot add road with fewer than 2 coordinate points. Skipping.")
            return

        speed_kph  = float(intervention.get("speedKph", 60))
        lane_count = int(intervention.get("laneCount", 2))
        speed_ms   = speed_kph / 3.6  # convert km/h → m/s

        try:
            # Attempt to create a new edge dynamically via TraCI
            # Note: TraCI doesn't natively support adding edges at runtime.
            # Workaround: we add the coordinates to the geometry cache so the
            # bottleneck output includes them, and adjust nearby edges to
            # model the capacity increase (as if the road/flyover already
            # existed and absorbed some of the traffic).

            edge_geo_cache[edge_id] = coordinates

            # Find nearby edges within ~200m and increase their capacity
            # (simulate traffic being distributed onto the new road)
            nearby_edges = _find_nearby_edges(coordinates)
            for near_eid in nearby_edges:
                try:
                    for lane_idx in range(traci.edge.getLaneNumber(near_eid)):
                        lane_id = f"{near_eid}_{lane_idx}"
                        cur_speed = traci.lane.getMaxSpeed(lane_id)
                        # Boost nearby edge speed (less congestion due to new road)
                        traci.lane.setMaxSpeed(lane_id, min(cur_speed * 1.3, speed_ms))
                except Exception:
                    continue

            log.info(f"  ✓ Added {action} '{edge_id}' — boosted {len(nearby_edges)} nearby edges")

        except Exception as exc:
            log.warning(f"  Failed to add road: {exc}")
        return

    if action == "delete-road":
        log.info(f"  🗑️ Deleting road: {edge_id}")
        try:
            lane_count = traci.edge.getLaneNumber(edge_id)
            for lane_idx in range(lane_count):
                lane_id = f"{edge_id}_{lane_idx}"
                # Block all traffic
                traci.lane.setDisallowed(lane_id, ["all"])
                # Set speed to 0
                traci.lane.setMaxSpeed(lane_id, 0)
                # Remove all vehicles currently on this lane
                for vid in traci.lane.getLastStepVehicleIDs(lane_id):
                    try:
                        traci.vehicle.remove(vid)
                    except Exception:
                        pass
            # Remove from geometry cache too
            edge_geo_cache.pop(edge_id, None)
            log.info(f"  ✗ Deleted road {edge_id} — all lanes closed, vehicles removed")
        except Exception:
            log.warning(f"  Edge '{edge_id}' not found. Skipping delete.")
        return

    # ── Standard actions on existing edges ────────────────────────────
    try:
        lane_count = traci.edge.getLaneNumber(edge_id)
    except Exception:
        log.warning(f"Edge '{edge_id}' not found in running SUMO network. Skipping.")
        return

    for lane_idx in range(lane_count):
        lane_id = f"{edge_id}_{lane_idx}"
        if action == "close":
            traci.lane.setDisallowed(lane_id, ["all"])
            log.info(f"  ✗ Closed lane {lane_id}")
        elif action == "reduce":
            current_speed = traci.lane.getMaxSpeed(lane_id)
            new_speed = current_speed * max(capacity, 0.1)
            traci.lane.setMaxSpeed(lane_id, new_speed)
            log.info(f"  ↓ Reduced speed on {lane_id} to {new_speed:.1f} m/s")
        elif action == "restore":
            traci.lane.setAllowed(lane_id, [])   # empty = all allowed
            log.info(f"  ✓ Restored lane {lane_id}")


def _find_nearby_edges(coordinates: list, radius_m: float = 200.0) -> list:
    """
    Find SUMO edges whose shape is within `radius_m` metres of the
    given coordinate path. Used when adding new roads to model the
    traffic redistribution effect.

    Returns a list of up to 20 nearby edge IDs.
    """
    nearby = []
    try:
        # Use the midpoint of the new road to search
        mid_idx = len(coordinates) // 2
        mid_lon, mid_lat = coordinates[mid_idx]
        # Convert WGS84 → SUMO internal coordinates
        x, y = traci.simulation.convertGeo(mid_lon, mid_lat, fromGeo=True)
        # Find nearby edges via TraCI neighborhood query
        for edge_id in traci.edge.getIDList():
            try:
                shape = traci.lane.getShape(edge_id + "_0")
                for sx, sy in shape:
                    dist = ((sx - x) ** 2 + (sy - y) ** 2) ** 0.5
                    if dist < radius_m:
                        nearby.append(edge_id)
                        break
            except Exception:
                continue
            if len(nearby) >= 20:
                break
    except Exception as exc:
        log.warning(f"Nearby edge search failed: {exc}")
    return nearby


# ─── Main loop ────────────────────────────────────────────────────────────────

def main():
    log.info("NCR-Nexus Simulation Engine starting …")

    sumo_proc     = start_sumo()
    if sumo_proc is None:
        log.error("SUMO could not start. Exiting.")
        sys.exit(1)

    edge_geo_cache = build_edge_geometry_cache()
    all_edges      = list(traci.edge.getIDList())

    consumer = make_consumer()
    producer = make_producer()

    log.info(f"Consuming from Kafka topic: {TOPIC_CONSUME}")

    def shutdown(sig, frame):
        log.info("Shutting down …")
        traci.close()
        sumo_proc.terminate()
        consumer.close()
        producer.close()
        sys.exit(0)

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT,  shutdown)

    for message in consumer:
        intervention = message.value
        intervention_id = intervention.get("interventionId", "unknown")
        log.info(
            f"Intervention received: id={intervention_id} "
            f"edge={intervention.get('edgeId')} action={intervention.get('action')}"
        )

        # 1. Apply network modification
        apply_intervention(intervention, edge_geo_cache)

        # 2. If the prompt specified a vehicle count (e.g. "200 cars"),
        #    inject that many vehicles near the pinned location so the
        #    simulation shows what happens under that traffic load.
        vehicle_count = int(intervention.get("vehicleCount", 0))
        if vehicle_count > 0:
            log.info(f"Injecting {vehicle_count} prompt-specified vehicles …")
            _inject_vehicles_near_pin(intervention, all_edges, vehicle_count)

        # 3. Get OD demand from AI predictor
        od_matrix = fetch_od_matrix()

        # 4. Inject OD-based demand vehicles
        inject_vehicles_from_od(od_matrix, all_edges)

        # 5. Fast-forward simulation
        log.info(f"Running {SIM_TICKS} simulation ticks …")
        for tick in range(SIM_TICKS):
            traci.simulationStep()

        # 6. Compute bottlenecks
        geojson = compute_hotspots(traci, edge_geo_cache, intervention_id)

        # Add prompt metadata to the GeoJSON for the frontend
        geojson["meta"] = {
            "interventionId": intervention_id,
            "action":         intervention.get("action", "unknown"),
            "vehicleCount":   vehicle_count,
            "description":    intervention.get("description", ""),
            "pinLocation":    intervention.get("pinLocation", {}),
        }
        log.info(f"Bottleneck features: {len(geojson['features'])}")

        # 7. Publish to Kafka
        producer.send(TOPIC_PUBLISH, value=geojson)
        producer.flush()
        log.info(f"Published to Kafka topic: {TOPIC_PUBLISH}")

        # 8. Write to Redis cache
        redis_client.setex("hotspots:latest", HOTSPOT_TTL, json.dumps(geojson))
        log.info(f"Hotspots cached in Redis (TTL={HOTSPOT_TTL}s)")


def _inject_vehicles_near_pin(intervention: dict, all_edges: list, count: int):
    """
    Inject `count` vehicles near the pinned location.
    Places vehicles on the nearest available SUMO edges to simulate
    the traffic load the user specified (e.g. "200 cars pass here").
    """
    import random

    pin = intervention.get("pinLocation", {})
    edge_id = str(intervention.get("edgeId", ""))

    # Try to find edges near the pin
    coords = intervention.get("coordinates", [])
    if coords:
        nearby = _find_nearby_edges(coords, radius_m=500)
    else:
        nearby = [edge_id] if edge_id else []

    # Fallback: use a random sample of network edges
    if not nearby:
        nearby = random.sample(all_edges[:100], min(10, len(all_edges)))

    count = min(count, 500)  # cap at 500 to prevent overload

    for i in range(count):
        vid = f"v_prompt_{int(time.time())}_{i}"
        try:
            # Pick a random source near the pin and a random destination
            src = random.choice(nearby)
            dst = random.choice(all_edges[:200])
            if src == dst:
                continue
            traci.route.add(f"route_{vid}", [src, dst])
            traci.vehicle.add(
                vehID=vid,
                routeID=f"route_{vid}",
                typeID="DEFAULT_VEHTYPE",
                depart="now",
            )
        except Exception:
            pass  # route not reachable


if __name__ == "__main__":
    main()
