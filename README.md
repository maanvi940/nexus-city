# NCR-Nexus 🧠 — The Twin-City Causal Traffic Brain

> **Predictive, causal traffic simulation sandbox for Noida & Ghaziabad, U.P.**
> City planners apply "God Mode" interventions and see future bottlenecks — before they happen.

---

## Architecture

```
┌──────────────────────────────────────────────────────────────────┐
│  Browser  —  http://localhost:3000                               │
│  Next.js + deck.gl (3D WebGL map)                                │
│  ┌──────────────┐  ┌──────────────────────────────────────────┐  │
│  │ Intervention │  │  Map: dark basemap + road GeoJsonLayer  │  │
│  │ Sidebar      │  │        + animated pulsing bottlenecks   │  │
│  └──────┬───────┘  └──────────────────────────────────────────┘  │
│         │  POST /api/intervention         WebSocket /live        │
└─────────┼─────────────────────────────────────┬──────────────────┘
          │                                     │
          ▼                                     │
┌─────────────────────┐   Kafka: TrafficHotspots│
│   api-gateway       │◄────────────────────────┤
│   Node.js / Express │                         │
│   Port 3001         │──► Redis hotspots:latest│
└────────┬────────────┘                         │
         │ Kafka: InterventionRequested          │
         ▼                                      │
┌─────────────────────┐   POST /predict         │
│  simulation-engine  │──────────────────────►  │
│  Python + SUMO/TraCI│  ai-predictor:8001      │
│                     │◄── OD matrix            │
│  ┌───────────────┐  │                         │
│  │ bottleneck.py │  │──────────────────────────┘
│  │ top-50 edges  │  │  Kafka: TrafficHotspots
│  └───────────────┘  │  Redis: hotspots:latest
└─────────────────────┘
         │
         ▼
┌─────────────────────┐    ┌────────────────────┐
│  calibration-service│    │  ai-predictor       │
│  TomTom Traffic API │    │  FastAPI + PyTorch  │
│  updates PostGIS    │    │  ST-GNN model       │
│  every 60 minutes   │    │  Port 8001          │
└─────────────────────┘    └────────────────────┘
         │
         ▼
┌─────────────────────────────────────────────┐
│  PostgreSQL 15 + PostGIS 3                  │
│  road_nodes, road_edges, edge_incidents,    │
│  simulation_snapshots                        │
└─────────────────────────────────────────────┘
         │
         ▼
┌─────────────────────────────────────────────┐
│  Apache Kafka + Zookeeper                  │  Topics:
│  Redis 7                                   │  - InterventionRequested
└─────────────────────────────────────────────┘  - TrafficHotspots
```

---

## Prerequisites

| Requirement | Version | Purpose |
|---|---|---|
| Docker Desktop | latest | Container orchestration |
| TomTom API Key | free tier | Live traffic calibration |
| MapTiler API Key | free tier | Dark basemap tiles |

> **No local Python/Node/SUMO installation needed** — everything runs inside Docker.

---

## Quick Start

### 1. Clone and configure

```bash
cd C:\Users\manvi\.gemini\antigravity\scratch\ncr-nexus

# Fill in your API keys (the only two values to change)
notepad .env
```

Change these two lines in `.env`:
```
TOMTOM_API_KEY=YOUR_TOMTOM_API_KEY_HERE
MAPTILER_API_KEY=YOUR_MAPTILER_API_KEY_HERE
```

### 2. Boot the full stack

```bash
docker-compose up --build -d
```

Wait ~90 seconds for all services to initialise (SUMO + Kafka take the longest).

### 3. Ingest the road network

This runs **once** — downloads Noida+Ghaziabad from OpenStreetMap and loads into PostGIS:

```bash
docker exec ncr-db-service python ingest_network.py
```

Expected output: `Ingestion complete.` — takes 3–8 minutes depending on network speed.

### 4. Open the dashboard

```
http://localhost:3000
```

Click any road segment → select action → **⚡ Run Simulation** → watch hotspots pulse.

---

## Service Ports

| Service | URL | Description |
|---|---|---|
| Frontend | http://localhost:3000 | Next.js dashboard |
| API Gateway | http://localhost:3001 | REST + WebSocket |
| AI Predictor | http://localhost:8001 | FastAPI ST-GNN |
| PostgreSQL | localhost:5432 | PostGIS database |
| Kafka | localhost:29092 | External access |
| Redis | localhost:6379 | Hotspot cache |

---

## API Reference

### `POST /api/intervention`
Trigger a God Mode network intervention:
```bash
curl -X POST http://localhost:3001/api/intervention \
  -H "Content-Type: application/json" \
  -d '{"edgeId": "gneE0", "action": "close", "capacity": 0}'
```
Actions: `close` | `reduce` | `restore`

### `GET /api/bottlenecks`
Fetch latest hotspot GeoJSON snapshot from Redis:
```bash
curl http://localhost:3001/api/bottlenecks | python -m json.tool
```

### `POST /api/predict/od-matrix` (ai-predictor direct)
```bash
curl -X POST http://localhost:8001/predict/od-matrix \
  -H "Content-Type: application/json" \
  -d '{"time_of_day": 9, "day_of_week": 1, "historical_counts": []}'
```

---

## What is Required to Train the ST-GNN

> See [`ai-training-pipeline/README_TRAINING.md`](ai-training-pipeline/README_TRAINING.md) for the full guide.

### Minimal requirements to train:

| Item | Source | Status |
|---|---|---|
| **Python environment** | `pip install -r ai-training-pipeline/requirements.txt` | ✅ scaffold ready |
| **MoRTH FASTag CSV** | [data.gov.in](https://data.gov.in) → search "NHAI FASTag" | Optional* |
| **Road topology (edge_index)** | Auto-generated from PostGIS after `ingest_network.py` | ✅ automatic |
| **GPU (recommended)** | Any CUDA-capable GPU for training | Optional (CPU works) |

> *Without a real CSV, synthetic Noida/Ghaziabad traffic data is auto-generated so you can train immediately.

### Train right now (synthetic data):
```bash
cd ai-training-pipeline
pip install -r requirements.txt
python train.py --epochs 50
# → production_weights.pt saved on completion
```

### Hot-swap trained weights into the running predictor:
```bash
docker cp production_weights.pt ncr-ai-predictor:/app/production_weights.pt
```

---

## Service Directory

```
ncr-nexus/
├── docker-compose.yml          ← Start everything here
├── .env                        ← API keys + DB credentials
├── db-service/                 ← PostGIS schema + network ingestion
│   ├── init.sql
│   ├── ingest_network.py
│   └── Dockerfile
├── calibration-service/        ← TomTom live traffic to PostGIS
│   ├── calibrate.py
│   └── Dockerfile
├── api-gateway/                ← Express REST + WebSocket
│   ├── src/index.js
│   └── Dockerfile
├── simulation-engine/          ← SUMO/TraCI physics engine
│   ├── main.py
│   ├── bottleneck.py
│   ├── sim.sumocfg
│   ├── routes.rou.xml
│   └── Dockerfile
├── ai-predictor/               ← FastAPI + PyTorch ST-GNN
│   ├── main.py
│   ├── model.py
│   └── Dockerfile
├── ai-training-pipeline/       ← Standalone model training (run locally)
│   ├── data_ingestion.py
│   ├── model.py
│   ├── train.py
│   └── README_TRAINING.md
└── ncr-nexus-client/           ← Next.js dashboard
    ├── app/
    │   ├── layout.tsx
    │   ├── page.tsx
    │   └── globals.css
    ├── components/
    │   ├── MapView.tsx
    │   ├── BottleneckLayer.tsx
    │   └── InterventionSidebar.tsx
    ├── hooks/
    │   └── useLiveBottlenecks.ts
    └── Dockerfile
```
#   n e x u s - c i t y  
 