# NCR-Nexus ST-GNN Training Pipeline

> **The Enterprise Bridge from MVP Weights to Production Intelligence**

---

## Why This Pipeline Exists

The NCR-Nexus hackathon / live demo MVP runs the ST-GNN with **randomly initialised weights**. This is intentional — it proves the entire microservice pipeline (Kafka → simulation-engine → ai-predictor → WebSocket → frontend) is wired correctly, end-to-end, without requiring weeks of data collection.

This `ai-training-pipeline/` directory is the **production upgrade path**: a fully scaffolded training system that ingests real historical Indian traffic data and produces `production_weights.pt` — a model file that the `ai-predictor` Docker container can hot-swap in at any time.

---

## Architecture

```
MoRTH FASTag CSV  ──┐
                    ├──►  data_ingestion.py  ──►  NCRTemporalDataset
DIVA Dataset CSVs  ──┘         │                        │
                               │   (sliding window      │
                               │    T=12 steps)         ▼
                                                    DataLoader
                                                        │
                                                        ▼
                                               ┌─────────────────┐
                                               │  TrafficSTGNN   │
                                               │                 │
                                               │  SpatialBlock   │  ← GCNConv × 2
                                               │  (road graph)   │    BatchNorm, ReLU
                                               │       ↓         │
                                               │  GRU Encoder    │  ← 2-layer GRU
                                               │  (time-series)  │
                                               │       ↓         │
                                               │  Linear Head    │  ← Sigmoid output
                                               └────────┬────────┘
                                                        │
                                              MSE Loss (Adam + CosineAnnealing)
                                                        │
                                                        ▼
                                              production_weights.pt
```

---

## Data Sources

### 1. MoRTH FASTag Volume Data
- **Publisher**: Ministry of Road Transport & Highways, Government of India
- **Portal**: [data.gov.in](https://data.gov.in) → search "NHAI FASTag toll plaza"
- **Format**: CSV with columns `toll_plaza_id`, `timestamp`, `vehicle_class`, `vehicle_count`, `plaza_lat`, `plaza_lon`
- **Coverage**: National Highways including NH-24 (Delhi–Ghaziabad), NH-58, NH-9
- **Value**: Provides ground-truth hourly vehicle volumes at the boundary nodes of the Noida/Ghaziabad network — exactly the time-series the GRU is trained to predict

### 2. DIVA – Dataset for Indian Vehicular Traffic Analysis
- **Description**: Curated GPS trajectory and intersection turning-movement dataset for Indian urban roads
- **Value**: Provides Origin-Destination matrices (who goes where, when) to seed SUMO vehicle routes with realistic demand patterns
- **Usage in this pipeline**: OD flows are converted into node-level volume estimates that augment the FASTag data sparsity

### 3. OSM Network Topology (automatic)
- Road graph topology (adjacency, lanes, speed limits) is downloaded by `db-service/ingest_network.py` via OSMnx
- The `edge_index` fed into the GCNConv layers is built directly from the PostGIS `road_edges` table — no manual topology engineering required

---

## Quick Start

```bash
# 1. Install dependencies
pip install -r requirements.txt

# 2a. Run with synthetic data (MVP smoke-test, no real CSV needed)
python train.py

# 2b. Run with real MoRTH FASTag data
python train.py --data /path/to/fastag_noida.csv --epochs 100

# 3. Resume interrupted training
python train.py --data /path/to/fastag_noida.csv --resume checkpoint_epoch_0050.pt

# 4. Deploy the trained weights into the running ai-predictor container
docker cp production_weights.pt ncr-ai-predictor:/app/production_weights.pt
docker exec ncr-ai-predictor kill -HUP 1   # triggers FastAPI hot-reload
```

---

## CLI Reference

| Flag | Default | Description |
|---|---|---|
| `--data` | *(synthetic)* | Path to MoRTH FASTag CSV |
| `--epochs` | `50` | Number of training epochs |
| `--batch-size` | `16` | Mini-batch size |
| `--lr` | `1e-3` | Initial learning rate (Adam) |
| `--hidden-dim` | `64` | GCN + GRU hidden state width |
| `--gru-layers` | `2` | Number of stacked GRU layers |
| `--history-steps` | `12` | Lookback window (12 × 15 min = 3 hrs) |
| `--resume` | *None* | Checkpoint `.pt` to resume from |

---

## Output Files

| File | Description |
|---|---|
| `production_weights.pt` | Final model state dict — mount into `ai-predictor` |
| `best_model.pt` | Checkpoint with lowest validation MSE |
| `checkpoint_epoch_NNNN.pt` | Periodic checkpoints (every 10 epochs) |
| `training_log.csv` | Epoch-by-epoch `train_loss`, `val_loss`, `lr` — plot to diagnose convergence |

---

## Evaluation Metrics

After training completes, assess model quality with:

```python
import torch, pandas as pd
from model import TrafficSTGNN

model = TrafficSTGNN()
model.load_state_dict(torch.load("production_weights.pt"))
model.eval()
# MAE and RMSE on the validation split are tracked in training_log.csv
```

Target benchmark on real FASTag data (based on comparable Indian ST-GNN literature):
- **MAE**: < 35 vehicles / 15-min slot
- **RMSE**: < 60 vehicles / 15-min slot

---

## How Trained Weights Improve the Simulation

```
Without trained weights (MVP):
  OD matrix ← random uniform demand
  SUMO vehicles ← arbitrary routes
  Bottleneck results ← structurally valid but not predictive

With production_weights.pt:
  OD matrix ← ST-GNN predicts zone-to-zone demand at T+1
              based on actual historical Noida/Ghaziabad patterns
  SUMO vehicles ← realistic morning-peak / evening-peak loading
  Bottleneck results ← match observed real-world congestion hotspots
                       (DND Flyway, Sector 18, Hindon Bridge, etc.)
```

This is the leap from **simulation toy** to **causal digital twin**.
