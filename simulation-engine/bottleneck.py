"""
simulation-engine/bottleneck.py
================================
Computes a composite congestion score for every SUMO edge and returns the
top-50 worst-performing edges as a GeoJSON FeatureCollection.

Congestion Score Formula
------------------------
    score = 0.6 × queue_length_m  +  0.4 × waiting_time_s

- queue_length_m   : halting vehicles × average vehicle length (5 m)
- waiting_time_s   : cumulative waiting time on the edge (TraCI)

The GeoJSON payload is published to the "TrafficHotspots" Kafka topic and
also written to Redis key "hotspots:latest" for the REST GET endpoint.
"""

import logging
from typing import List, Dict, Any

log = logging.getLogger(__name__)

AVG_VEHICLE_LENGTH_M = 5.0     # metres
TOP_N                = 50      # number of worst edges to report


def compute_hotspots(
    traci,
    edge_geometries: Dict[str, List[List[float]]],
    intervention_id: str = "",
) -> Dict[str, Any]:
    """
    Query TraCI for queue lengths and waiting times on all SUMO edges,
    rank by composite score, and return the top-N as GeoJSON.

    Parameters
    ----------
    traci : module
        The live TraCI connection (imported from traci package).
    edge_geometries : dict
        Mapping of edge_id → list of [lon, lat] coordinate pairs.
        Pre-built from the SUMO .net.xml so we don't query TraCI geometry
        on every step (expensive).
    intervention_id : str
        The UUID of the intervention that triggered this simulation run.
        Included in the GeoJSON properties for traceability.

    Returns
    -------
    dict
        GeoJSON FeatureCollection with up to TOP_N LineString features.
        Each feature carries:
          - score            (float)   — composite congestion score
          - queue_length_m   (float)   — halting queue length in metres
          - waiting_time_s   (float)   — cumulative edge waiting time
          - vehicle_count    (int)     — number of vehicles on edge
          - intervention_id  (str)
    """
    all_edge_ids = traci.edge.getIDList()
    scored = []

    for edge_id in all_edge_ids:
        try:
            halting_count  = traci.edge.getLastStepHaltingNumber(edge_id)
            vehicle_count  = traci.edge.getLastStepVehicleNumber(edge_id)
            waiting_time_s = traci.edge.getWaitingTime(edge_id)
        except Exception:
            continue   # internal SUMO edges (connectors) can raise

        queue_m = halting_count * AVG_VEHICLE_LENGTH_M
        score   = 0.6 * queue_m + 0.4 * waiting_time_s

        if score <= 0:
            continue

        scored.append({
            "edge_id":        edge_id,
            "score":          round(score, 2),
            "queue_length_m": round(queue_m, 2),
            "waiting_time_s": round(waiting_time_s, 2),
            "vehicle_count":  vehicle_count,
        })

    # Sort descending by composite score, take top-N
    top_edges = sorted(scored, key=lambda x: x["score"], reverse=True)[:TOP_N]

    log.info(
        f"Bottleneck scan: {len(scored)} congested edges found, "
        f"reporting top {len(top_edges)}."
    )

    # Build GeoJSON FeatureCollection
    features = []
    for edge in top_edges:
        eid   = edge["edge_id"]
        coords = edge_geometries.get(eid)

        # Fallback: if geometry not in cache, use a point at [0,0]
        if not coords or len(coords) < 2:
            geometry = {"type": "Point", "coordinates": [77.39, 28.63]}  # Noida centroid
        else:
            geometry = {"type": "LineString", "coordinates": coords}

        features.append({
            "type": "Feature",
            "geometry": geometry,
            "properties": {
                "edge_id":        eid,
                "score":          edge["score"],
                "queue_length_m": edge["queue_length_m"],
                "waiting_time_s": edge["waiting_time_s"],
                "vehicle_count":  edge["vehicle_count"],
                "intervention_id": intervention_id,
                # Normalised severity 0–1 for frontend colour mapping
                "severity": min(edge["score"] / 500.0, 1.0),
            },
        })

    return {
        "type":     "FeatureCollection",
        "features": features,
    }
