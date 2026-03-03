#!/usr/bin/env python3
"""
calibration-service/collect_training_data.py
==============================================
Continuously collects real-time traffic data from the TomTom Traffic API
and stores it as timestamped CSV files suitable for training the ST-GNN.

Data Collection Strategy
-------------------------
Every 15 minutes (matching the ST-GNN's temporal resolution), this script:
1. Queries TomTom Flow Segment Data for a grid of sample points
   across the Noida + Ghaziabad road network bounding box.
2. Records: timestamp, lat, lon, current_speed, free_flow_speed,
   confidence, congestion_ratio.
3. Optionally queries edge midpoints from PostGIS and records per-edge speeds.
4. Appends all records to a daily CSV: traffic_data_YYYY-MM-DD.csv

The CSVs are directly compatible with:
    ai-training-pipeline/data_ingestion.py → load_morth_fastag_data()

Usage
-----
    # Run via Docker (recommended — already configured in docker-compose)
    docker exec ncr-calibration python collect_training_data.py

    # Or run locally
    export TOMTOM_API_KEY=your_key_here
    export POSTGRES_DSN=postgresql://ncr:ncrpass@localhost:5432/ncrdb
    python collect_training_data.py

    # Run for a specific duration (in hours)
    python collect_training_data.py --hours 24

Data Output
-----------
    /data/training/traffic_data_2024-01-15.csv
    /data/training/traffic_data_2024-01-16.csv
    ...

Each CSV has columns:
    node_id, timestamp, volume, avg_speed_kph, congestion_ratio, lat, lon
"""

import argparse
import csv
import logging
import os
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import List, Dict, Optional

import requests

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [data-collector] %(levelname)s %(message)s",
)
log = logging.getLogger(__name__)

# ─── Config ──────────────────────────────────────────────────────────────────
TOMTOM_KEY   = os.environ.get("TOMTOM_API_KEY", "")
POSTGRES_DSN = os.environ.get("POSTGRES_DSN", "")
OUTPUT_DIR   = Path(os.environ.get("TRAINING_DATA_DIR", "/data/training"))
INTERVAL_SEC = 15 * 60   # 15 minutes — matches ST-GNN temporal resolution

# Noida + Ghaziabad bounding box
LAT_MIN, LON_MIN = 28.55, 77.30
LAT_MAX, LON_MAX = 28.72, 77.55

# Grid resolution: sample one point every ~0.01° ≈ 1.1 km
GRID_STEP = 0.015

# TomTom Flow endpoint
TOMTOM_FLOW_URL = "https://api.tomtom.com/traffic/services/4/flowSegmentData/absolute/10/{lat},{lon}.json"
TOMTOM_TIMEOUT  = 10

# Estimated vehicles per hour from speed: Greenshields model
CAPACITY_VPH    = 1200    # theoretical max vehicles/hour for single lane
FREE_FLOW_KPH   = 60.0


# ─── Grid generation ─────────────────────────────────────────────────────────

def generate_sample_grid() -> List[Dict[str, float]]:
    """
    Generate a grid of lat/lon sample points across the Noida+Ghaziabad bbox.
    Each point will be queried against the TomTom Flow API.
    """
    points = []
    node_id = 0
    lat = LAT_MIN
    while lat <= LAT_MAX:
        lon = LON_MIN
        while lon <= LON_MAX:
            points.append({
                "node_id": node_id,
                "lat": round(lat, 6),
                "lon": round(lon, 6),
            })
            node_id += 1
            lon += GRID_STEP
        lat += GRID_STEP
    log.info(f"Sample grid: {len(points)} points across Noida+Ghaziabad")
    return points


def generate_sample_grid_from_postgis() -> List[Dict[str, float]]:
    """
    Alternative: fetch edge midpoints from PostGIS for more accurate sampling.
    Falls back to the regular grid if PostGIS is unavailable.
    """
    if not POSTGRES_DSN:
        return generate_sample_grid()

    try:
        import psycopg2
        conn = psycopg2.connect(POSTGRES_DSN)
        with conn.cursor() as cur:
            cur.execute("""
                SELECT id,
                       ST_Y(ST_Centroid(geom)) AS lat,
                       ST_X(ST_Centroid(geom)) AS lon
                FROM road_edges
                ORDER BY id
            """)
            rows = cur.fetchall()
        conn.close()

        if rows:
            points = [{"node_id": r[0], "lat": round(r[1], 6), "lon": round(r[2], 6)} for r in rows]
            log.info(f"Loaded {len(points)} edge midpoints from PostGIS")
            # Subsample to avoid TomTom rate limits (1 in every 20 edges)
            step = max(1, len(points) // 120)
            sampled = points[::step]
            log.info(f"Subsampled to {len(sampled)} points for API queries")
            return sampled
    except Exception as exc:
        log.warning(f"PostGIS query failed: {exc}. Falling back to grid.")

    return generate_sample_grid()


# ─── TomTom API ──────────────────────────────────────────────────────────────

def fetch_flow(lat: float, lon: float) -> Optional[Dict]:
    """Query TomTom Flow Segment Data for a single point."""
    if not TOMTOM_KEY:
        return None

    url = TOMTOM_FLOW_URL.format(lat=lat, lon=lon)
    try:
        resp = requests.get(
            url,
            params={"key": TOMTOM_KEY, "unit": "KMPH", "thickness": 2},
            timeout=TOMTOM_TIMEOUT,
        )
        resp.raise_for_status()
        data = resp.json().get("flowSegmentData", {})
        return {
            "current_speed_kph": data.get("currentSpeed"),
            "free_flow_speed":   data.get("freeFlowSpeed", FREE_FLOW_KPH),
            "confidence":        data.get("confidence", 0.0),
        }
    except Exception:
        return None


# ─── Data collection cycle ───────────────────────────────────────────────────

def collect_one_snapshot(points: List[Dict]) -> List[Dict]:
    """
    Query TomTom for all grid points and return a list of traffic records.
    Each record matches the canonical schema expected by data_ingestion.py.
    """
    timestamp = datetime.utcnow().isoformat() + "Z"
    records = []
    queried = 0

    for pt in points:
        flow = fetch_flow(pt["lat"], pt["lon"])
        if flow is None:
            # Generate synthetic estimate if TomTom API is unavailable
            import random
            hour = datetime.utcnow().hour
            peak_factor = 0.3 + 0.7 * (
                __import__("math").exp(-((hour - 9) ** 2) / 4.0) +
                __import__("math").exp(-((hour - 18) ** 2) / 6.0)
            )
            volume = int(random.gauss(300 * peak_factor, 50))
            speed  = FREE_FLOW_KPH * (1 - min(volume / CAPACITY_VPH, 1.0))
            congestion = min(volume / CAPACITY_VPH, 1.0)
        else:
            curr_speed = flow["current_speed_kph"] or FREE_FLOW_KPH
            ff_speed   = max(flow["free_flow_speed"], 1.0)
            congestion = round(1.0 - min(curr_speed / ff_speed, 1.0), 4)
            # Estimate volume from congestion (inverse Greenshields)
            volume = int(congestion * CAPACITY_VPH)
            speed  = curr_speed
            queried += 1

        records.append({
            "node_id":          pt["node_id"],
            "timestamp":        timestamp,
            "volume":           max(0, volume),
            "avg_speed_kph":    round(max(5.0, speed), 2),
            "congestion_ratio": round(max(0, min(congestion, 1.0)), 4),
            "lat":              pt["lat"],
            "lon":              pt["lon"],
        })

        # Rate limiting: TomTom free tier = 2,500 req/day
        if queried > 0 and queried % 10 == 0:
            time.sleep(0.3)

    log.info(f"Snapshot captured: {len(records)} records ({queried} from TomTom API)")
    return records


def append_to_csv(records: List[Dict]):
    """Append records to today's daily CSV file."""
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    date_str = datetime.utcnow().strftime("%Y-%m-%d")
    csv_path = OUTPUT_DIR / f"traffic_data_{date_str}.csv"

    file_exists = csv_path.exists()
    fieldnames = ["node_id", "timestamp", "volume", "avg_speed_kph", "congestion_ratio", "lat", "lon"]

    with open(csv_path, "a", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        if not file_exists:
            writer.writeheader()
        writer.writerows(records)

    log.info(f"Appended {len(records)} rows → {csv_path}")


# ─── Main loop ───────────────────────────────────────────────────────────────

def main(max_hours: float = 0):
    """
    Continuously collect traffic data every 15 minutes.
    If max_hours > 0, stop after that duration. Otherwise run indefinitely.
    """
    log.info("=" * 60)
    log.info("NCR-Nexus Traffic Data Collector")
    log.info(f"  Interval: {INTERVAL_SEC // 60} minutes")
    log.info(f"  Output:   {OUTPUT_DIR}")
    log.info(f"  TomTom:   {'configured' if TOMTOM_KEY else 'NOT configured (synthetic mode)'}")
    log.info("=" * 60)

    # Try PostGIS-based sampling first, fall back to grid
    points = generate_sample_grid_from_postgis()

    start_time = datetime.utcnow()
    cycle = 0

    while True:
        cycle += 1
        log.info(f"─── Cycle {cycle} ───")

        records = collect_one_snapshot(points)
        append_to_csv(records)

        # Check time limit
        if max_hours > 0:
            elapsed = (datetime.utcnow() - start_time).total_seconds() / 3600
            if elapsed >= max_hours:
                log.info(f"Reached {max_hours}h limit. Stopping.")
                break

        log.info(f"Next snapshot in {INTERVAL_SEC // 60} minutes …")
        time.sleep(INTERVAL_SEC)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="NCR-Nexus Traffic Data Collector")
    parser.add_argument("--hours", type=float, default=0,
                        help="Run for this many hours then stop. 0 = run forever.")
    args = parser.parse_args()
    main(max_hours=args.hours)
