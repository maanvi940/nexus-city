#!/usr/bin/env python3
"""
db-service/ingest_network.py
Downloads the drivable road network for Noida and Ghaziabad using OSMnx,
cleans the topology, merges both cities into one continuous graph, and
loads the geometries + edge attributes into PostGIS.

Also exports the graph as a SUMO-compatible .net.xml file via netconvert.

Usage (run inside Docker container or locally):
    python ingest_network.py
"""

import os
import logging
import subprocess
import tempfile
from pathlib import Path

import osmnx as ox
import geopandas as gpd
import networkx as nx
from shapely.geometry import Point, LineString
from sqlalchemy import create_engine, text
from geoalchemy2 import Geometry, WKTElement

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger(__name__)

# ─── Config ──────────────────────────────────────────────────────────────────
POSTGRES_DSN = os.getenv(
    "POSTGRES_DSN",
    "postgresql://ncr:ncrpass@localhost:5432/ncrdb"
)
SUMO_NET_OUTPUT = Path(os.getenv("SUMO_NET_PATH", "/data/noida_gzb.net.xml"))
PLACES = ["Noida, Uttar Pradesh, India", "Ghaziabad, Uttar Pradesh, India"]
DEFAULT_SPEED_KPH = 40.0          # fallback when OSM maxspeed tag is absent
DEFAULT_LANES     = 1

# ─── OSMnx settings ──────────────────────────────────────────────────────────
ox.settings.log_console = False
ox.settings.use_cache   = True
ox.settings.useful_tags_way = [
    "name", "highway", "maxspeed", "lanes", "oneway", "length"
]


def download_and_merge_graph() -> nx.MultiDiGraph:
    """Download road graphs for all PLACES and compose into one MultiDiGraph."""
    graphs = []
    for place in PLACES:
        log.info(f"Downloading road network for: {place}")
        G = ox.graph_from_place(place, network_type="drive", simplify=True)
        graphs.append(G)
        log.info(f"  → {G.number_of_nodes()} nodes, {G.number_of_edges()} edges")

    log.info("Composing city graphs into one merged network …")
    merged = nx.compose_all(graphs)
    # Remove self-loops and isolated nodes
    merged.remove_edges_from(nx.selfloop_edges(merged))
    merged = ox.utils_graph.get_largest_component(merged, strongly=True)
    log.info(f"Merged graph: {merged.number_of_nodes()} nodes, {merged.number_of_edges()} edges")
    return merged


def _parse_speed(raw) -> float:
    """Parse OSM maxspeed tag to a float (km/h). Handles 'XX mph', lists, etc."""
    if raw is None:
        return DEFAULT_SPEED_KPH
    if isinstance(raw, list):
        raw = raw[0]
    raw = str(raw).strip().lower()
    if "mph" in raw:
        try:
            return float(raw.replace("mph", "").strip()) * 1.60934
        except ValueError:
            return DEFAULT_SPEED_KPH
    try:
        return float(raw)
    except ValueError:
        return DEFAULT_SPEED_KPH


def _parse_lanes(raw) -> int:
    """Parse OSM lanes tag to int."""
    if raw is None:
        return DEFAULT_LANES
    if isinstance(raw, list):
        raw = raw[0]
    try:
        return max(1, int(raw))
    except (ValueError, TypeError):
        return DEFAULT_LANES


def load_to_postgis(G: nx.MultiDiGraph, engine) -> None:
    """Write road_nodes and road_edges to PostGIS via raw SQL inserts."""
    log.info("Loading road_nodes …")
    with engine.begin() as conn:
        conn.execute(text("TRUNCATE road_nodes CASCADE"))
        for node_id, data in G.nodes(data=True):
            lat = data.get("y")
            lon = data.get("x")
            if lat is None or lon is None:
                continue
            geom_wkt = f"SRID=4326;POINT({lon} {lat})"
            conn.execute(
                text(
                    "INSERT INTO road_nodes (id, osmid, geom, street_count) "
                    "VALUES (:id, :osmid, ST_GeomFromEWKT(:geom), :sc) "
                    "ON CONFLICT (id) DO NOTHING"
                ),
                {"id": node_id, "osmid": node_id, "geom": geom_wkt, "sc": data.get("street_count", 0)},
            )
    log.info("road_nodes loaded ✓")

    log.info("Loading road_edges …")
    inserted = 0
    with engine.begin() as conn:
        conn.execute(text("TRUNCATE road_edges CASCADE"))
        for u, v, data in G.edges(data=True):
            # Build LineString geometry from node coordinates
            u_data = G.nodes[u]
            v_data = G.nodes[v]
            geom_coords = data.get("geometry")
            if geom_coords is not None:
                # osmnx stores the geometry as a shapely LineString
                coords_wkt = geom_coords.wkt
            else:
                coords_wkt = LineString(
                    [(u_data["x"], u_data["y"]), (v_data["x"], v_data["y"])]
                ).wkt
            geom_wkt = f"SRID=4326;{coords_wkt}"

            conn.execute(
                text(
                    "INSERT INTO road_edges "
                    "(osmid, u, v, name, highway, length_m, speed_kph, lanes, oneway, geom) "
                    "VALUES (:osmid, :u, :v, :name, :hw, :length, :speed, :lanes, :oneway, "
                    "ST_GeomFromEWKT(:geom))"
                ),
                {
                    "osmid":  data.get("osmid", 0),
                    "u":      u,
                    "v":      v,
                    "name":   str(data.get("name", ""))[:255] if data.get("name") else None,
                    "hw":     str(data.get("highway", ""))[:64] if data.get("highway") else None,
                    "length": float(data.get("length", 0.0)),
                    "speed":  _parse_speed(data.get("maxspeed")),
                    "lanes":  _parse_lanes(data.get("lanes")),
                    "oneway": bool(data.get("oneway", False)),
                    "geom":   geom_wkt,
                },
            )
            inserted += 1
    log.info(f"road_edges loaded: {inserted} edges ✓")


def export_sumo_net(G: nx.MultiDiGraph) -> None:
    """Export the merged graph to a SUMO .net.xml file using netconvert."""
    SUMO_NET_OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        osm_path = Path(tmp) / "network.osm"
        log.info(f"Saving OSM XML to {osm_path} …")
        ox.save_graph_xml(G, filepath=str(osm_path))
        log.info("Running netconvert …")
        result = subprocess.run(
            [
                "netconvert",
                "--osm-files", str(osm_path),
                "--output-file", str(SUMO_NET_OUTPUT),
                "--geometry.remove", "--roundabouts.guess",
                "--ramps.guess",
                "--junctions.join",
                "--tls.guess-signals", "--tls.discard-loaded",
                "--no-warnings",
            ],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            log.warning(f"netconvert stderr: {result.stderr[:500]}")
        else:
            log.info(f"SUMO network written to {SUMO_NET_OUTPUT} ✓")


def main():
    engine = create_engine(POSTGRES_DSN, pool_pre_ping=True)
    G = download_and_merge_graph()
    load_to_postgis(G, engine)
    export_sumo_net(G)
    log.info("Ingestion complete.")


if __name__ == "__main__":
    main()
