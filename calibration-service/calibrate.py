#!/usr/bin/env python3
"""
calibration-service/calibrate.py
==================================
Fetches live traffic data from the TomTom Traffic API and writes it into
the PostGIS road_edges table (current_speed_kph, congestion_ratio) so that
the simulation-engine boots with a calibrated real-world baseline.

Runs once on startup, then repeats every 60 minutes via APScheduler.

TomTom Endpoints Used
---------------------
1. Flow Segment Data  — current speed per road segment tile
   GET /traffic/services/4/flowSegmentData/absolute/10/{pointLat},{pointLon}.json

2. Incident Details   — active accidents, closures, jams
   GET /traffic/services/5/incidentDetails

Environment Variables
---------------------
    TOMTOM_API_KEY   : Your TomTom Developer API key
    POSTGRES_DSN     : e.g. postgresql://ncr:ncrpass@postgres:5432/ncrdb
"""

import logging
import os
import time
from typing import Optional

import requests
import psycopg2
from apscheduler.schedulers.blocking import BlockingScheduler

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger(__name__)

# ─── Config ──────────────────────────────────────────────────────────────────
TOMTOM_KEY   = os.environ["TOMTOM_API_KEY"]
POSTGRES_DSN = os.environ["POSTGRES_DSN"]
INTERVAL_MIN = 60    # re-calibrate every 60 minutes

# Bounding box for Noida + Ghaziabad (lat_min, lon_min, lat_max, lon_max)
NCR_BBOX = (28.55, 77.30, 28.72, 77.55)

# TomTom base URLs
TOMTOM_FLOW_URL      = "https://api.tomtom.com/traffic/services/4/flowSegmentData/absolute/10/{lat},{lon}.json"
TOMTOM_INCIDENT_URL  = "https://api.tomtom.com/traffic/services/5/incidentDetails"

TOMTOM_TIMEOUT = 10   # seconds


# ─── TomTom API calls ────────────────────────────────────────────────────────

def fetch_flow_for_point(lat: float, lon: float) -> Optional[dict]:
    """
    Fetch TomTom Flow Segment Data for a single lat/lon point.
    Returns a dict with { current_speed, free_flow_speed, confidence } or None.
    """
    url = TOMTOM_FLOW_URL.format(lat=round(lat, 5), lon=round(lon, 5))
    try:
        resp = requests.get(
            url,
            params={"key": TOMTOM_KEY, "unit": "KMPH", "thickness": 2},
            timeout=TOMTOM_TIMEOUT,
        )
        resp.raise_for_status()
        data = resp.json().get("flowSegmentData", {})
        return {
            "current_speed_kph":  data.get("currentSpeed", None),
            "free_flow_speed":    data.get("freeFlowSpeed", 60.0),
            "confidence":         data.get("confidence", 0.0),
        }
    except Exception as exc:
        log.warning(f"TomTom flow fetch failed for ({lat},{lon}): {exc}")
        return None


def fetch_incidents() -> list:
    """
    Fetch all active traffic incidents inside the Noida+Ghaziabad bounding box.
    Returns a list of incident dicts.
    """
    lat_min, lon_min, lat_max, lon_max = NCR_BBOX
    bbox_str = f"{lon_min},{lat_min},{lon_max},{lat_max}"
    try:
        resp = requests.get(
            TOMTOM_INCIDENT_URL,
            params={
                "key":      TOMTOM_KEY,
                "bbox":     bbox_str,
                "fields":   "{incidents{type,geometry{coordinates},properties{id,iconCategory,magnitudeOfDelay,events{description,code},startTime,endTime}}}",
                "language": "en-GB",
                "timeValidityFilter": "present",
            },
            timeout=TOMTOM_TIMEOUT,
        )
        resp.raise_for_status()
        return resp.json().get("incidents", [])
    except Exception as exc:
        log.warning(f"TomTom incident fetch failed: {exc}")
        return []


# ─── PostGIS writers ─────────────────────────────────────────────────────────

def get_db_connection():
    return psycopg2.connect(POSTGRES_DSN)


def calibrate_edge_speeds(conn) -> int:
    """
    Sample TomTom flow data at the midpoint of every road_edge, then
    UPDATE road_edges SET current_speed_kph = ..., congestion_ratio = ...
    Returns number of rows updated.
    """
    log.info("Fetching road_edges midpoints from PostGIS …")
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id,
                   ST_Y(ST_Centroid(geom)) AS lat,
                   ST_X(ST_Centroid(geom)) AS lon,
                   speed_kph
            FROM road_edges
            ORDER BY id
            """
        )
        edges = cur.fetchall()

    updated = 0
    log.info(f"Calibrating {len(edges)} edges via TomTom Flow API …")

    with conn.cursor() as cur:
        for edge_id, lat, lon, free_speed in edges:
            flow = fetch_flow_for_point(lat, lon)
            if flow is None:
                continue

            curr_speed = flow["current_speed_kph"] or free_speed
            ff_speed   = max(flow["free_flow_speed"] or free_speed, 1.0)
            congestion = round(1.0 - min(curr_speed / ff_speed, 1.0), 4)

            cur.execute(
                """
                UPDATE road_edges
                   SET current_speed_kph = %s,
                       congestion_ratio  = %s
                 WHERE id = %s
                """,
                (round(curr_speed, 2), congestion, edge_id),
            )
            updated += 1

            # Gentle rate-limiting — TomTom free tier: 2,500 req/day
            # We sample 1 in 20 edges to stay within limits on large networks
            if updated % 20 == 0:
                time.sleep(0.5)

    conn.commit()
    log.info(f"Speed calibration complete: {updated} edges updated.")
    return updated


def store_incidents(conn, incidents: list) -> int:
    """
    Upsert TomTom incidents into edge_incidents table.
    Nearest road_edge is found via PostGIS ST_DWithin.
    """
    if not incidents:
        return 0

    stored = 0
    with conn.cursor() as cur:
        # Clear stale incidents
        cur.execute("DELETE FROM edge_incidents WHERE fetched_at < NOW() - INTERVAL '2 hours'")

        for inc in incidents:
            props = inc.get("properties", {})
            geom  = inc.get("geometry", {})
            coords = geom.get("coordinates")
            if not coords:
                continue

            # Point geometry (first coordinate of the incident geometry)
            if isinstance(coords[0], list):
                lon, lat = coords[0][0], coords[0][1]
            else:
                lon, lat = coords[0], coords[1]

            incident_type = props.get("iconCategory", "UNKNOWN")
            severity      = props.get("magnitudeOfDelay", 1)
            description   = ""
            events = props.get("events", [])
            if events:
                description = events[0].get("description", "")

            # Find nearest road_edge within 200m
            cur.execute(
                """
                SELECT id FROM road_edges
                WHERE ST_DWithin(
                    geom::geography,
                    ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography,
                    200
                )
                ORDER BY geom::geography <-> ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography
                LIMIT 1
                """,
                (lon, lat, lon, lat),
            )
            row = cur.fetchone()
            edge_id = row[0] if row else None

            cur.execute(
                """
                INSERT INTO edge_incidents
                    (edge_id, tomtom_id, incident_type, severity, description, geom)
                VALUES (%s, %s, %s, %s, %s, ST_SetSRID(ST_MakePoint(%s, %s), 4326))
                """,
                (
                    edge_id,
                    props.get("id", ""),
                    incident_type,
                    severity,
                    description[:500],
                    lon, lat,
                ),
            )
            stored += 1

    conn.commit()
    log.info(f"Incidents stored: {stored}")
    return stored


# ─── Main calibration job ─────────────────────────────────────────────────────

def run_calibration():
    """One full calibration cycle: speeds + incidents."""
    log.info("─── Calibration cycle starting ───")
    try:
        conn = get_db_connection()
        calibrate_edge_speeds(conn)
        incidents = fetch_incidents()
        store_incidents(conn, incidents)
        conn.close()
        log.info("─── Calibration cycle complete ───")
    except Exception as exc:
        log.error(f"Calibration cycle failed: {exc}", exc_info=True)


def main():
    # Run once immediately on startup
    run_calibration()

    # Then schedule every INTERVAL_MIN minutes
    scheduler = BlockingScheduler()
    scheduler.add_job(
        run_calibration,
        trigger="interval",
        minutes=INTERVAL_MIN,
        id="calibration_job",
    )
    log.info(f"Scheduler started — will re-calibrate every {INTERVAL_MIN} minutes.")
    scheduler.start()


if __name__ == "__main__":
    main()
