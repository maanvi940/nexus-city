-- Enable PostGIS extension
CREATE EXTENSION IF NOT EXISTS postgis;
CREATE EXTENSION IF NOT EXISTS postgis_topology;

-- ─────────────────────────────────────────────────────────────
-- Road Nodes (OSM intersections / graph vertices)
-- ─────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS road_nodes (
    id          BIGINT PRIMARY KEY,          -- OSM node ID
    osmid       BIGINT,
    geom        GEOMETRY(Point, 4326) NOT NULL,
    street_count INT DEFAULT 0               -- number of connected edges
);

CREATE INDEX IF NOT EXISTS idx_road_nodes_geom ON road_nodes USING GIST (geom);

-- ─────────────────────────────────────────────────────────────
-- Road Edges (OSM ways / graph arcs)
-- ─────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS road_edges (
    id                  SERIAL PRIMARY KEY,
    osmid               BIGINT,
    u                   BIGINT REFERENCES road_nodes(id),  -- source node
    v                   BIGINT REFERENCES road_nodes(id),  -- target node
    name                TEXT,
    highway             TEXT,
    length_m            FLOAT NOT NULL DEFAULT 0,
    speed_kph           FLOAT NOT NULL DEFAULT 40,         -- OSM maxspeed tag
    lanes               INT   NOT NULL DEFAULT 1,
    oneway              BOOLEAN DEFAULT FALSE,
    -- Live calibration columns (updated by calibration-service)
    current_speed_kph   FLOAT,
    congestion_ratio    FLOAT,                             -- 0.0 (free) – 1.0 (jammed)
    -- Geometry
    geom                GEOMETRY(LineString, 4326) NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_road_edges_geom ON road_edges USING GIST (geom);
CREATE INDEX IF NOT EXISTS idx_road_edges_uv   ON road_edges (u, v);
CREATE INDEX IF NOT EXISTS idx_road_edges_osmid ON road_edges (osmid);

-- ─────────────────────────────────────────────────────────────
-- Traffic Incidents (written by calibration-service from TomTom)
-- ─────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS edge_incidents (
    id              SERIAL PRIMARY KEY,
    edge_id         INT REFERENCES road_edges(id),
    tomtom_id       TEXT,
    incident_type   TEXT,                   -- ACCIDENT, ROAD_CLOSED, JAM, etc.
    severity        INT,                    -- 1 = minor, 4 = major
    description     TEXT,
    geom            GEOMETRY(Point, 4326),
    fetched_at      TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_incidents_edge  ON edge_incidents (edge_id);
CREATE INDEX IF NOT EXISTS idx_incidents_geom  ON edge_incidents USING GIST (geom);

-- ─────────────────────────────────────────────────────────────
-- Simulation Snapshots (written by simulation-engine)
-- ─────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS simulation_snapshots (
    id              SERIAL PRIMARY KEY,
    intervention_id TEXT,
    simulated_at    TIMESTAMPTZ DEFAULT NOW(),
    payload         JSONB               -- GeoJSON FeatureCollection of top-50 hotspots
);
