"""
ai-predictor/main.py
=====================
FastAPI microservice wrapping the TrafficSTGNN model.
Exposes a single endpoint:

    POST /predict/od-matrix
        Body: { time_of_day: int, day_of_week: int, historical_counts: list }
        Returns: { od_matrix: [[float, ...], ...], zones: int, generated_at: str }

The model runs with random (or loaded) weights. If production_weights.pt
exists in /app, it is loaded automatically on startup.
"""

import logging
import os
import datetime
from pathlib import Path
from typing import List, Optional

import numpy as np
import torch
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
import uvicorn

from model import TrafficSTGNN

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger(__name__)

# ─── Config ───────────────────────────────────────────────────────────────────
WEIGHTS_PATH   = os.getenv("WEIGHTS_PATH", "/app/production_weights.pt")
NUM_ZONES      = int(os.getenv("NUM_ZONES", "30"))      # number of OD zones
NODE_FEATURES  = 5
HIDDEN_DIM     = 64
GRU_LAYERS     = 2

# ─── Model bootstrap ──────────────────────────────────────────────────────────
device = torch.device("cuda" if torch.cuda.is_available() else "cpu")

model = TrafficSTGNN(
    node_features=NODE_FEATURES,
    hidden_dim=HIDDEN_DIM,
    gru_layers=GRU_LAYERS,
)
model.to(device)

if Path(WEIGHTS_PATH).exists():
    log.info(f"Loading production weights from {WEIGHTS_PATH} …")
    state = torch.load(WEIGHTS_PATH, map_location=device)
    model.load_state_dict(state)
    log.info("Production weights loaded ✓")
else:
    log.warning(
        f"No weights file at {WEIGHTS_PATH}. "
        "Running with random initialisation (MVP demo mode). "
        "Run ai-training-pipeline/train.py to generate production_weights.pt."
    )

model.eval()

# ─── FastAPI app ──────────────────────────────────────────────────────────────
app = FastAPI(
    title="NCR-Nexus AI Predictor",
    description="ST-GNN Origin-Destination demand prediction for Noida/Ghaziabad",
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# ─── Request / Response schemas ───────────────────────────────────────────────

class ODPredictRequest(BaseModel):
    time_of_day:       int = 8          # 0–23 hour
    day_of_week:       int = 1          # 0=Mon … 6=Sun
    historical_counts: Optional[List[float]] = []

class ODPredictResponse(BaseModel):
    od_matrix:    List[List[float]]
    zones:        int
    generated_at: str


# ─── Prediction logic ─────────────────────────────────────────────────────────

def build_dummy_graph(time_of_day: int, day_of_week: int):
    """
    Build a minimal PyTorch Geometric Data object representing the
    Noida/Ghaziabad zone graph for inference.

    In production this is built from the PostGIS road_nodes + road_edges
    tables filtered to zone-level aggregates.
    For the MVP a synthetic zone graph with NUM_ZONES nodes is used.
    """
    from torch_geometric.data import Data

    N = NUM_ZONES
    # Chain topology: zone_0 → zone_1 → ... → zone_N-1 (bidirectional)
    src = list(range(N - 1)) + list(range(1, N))
    dst = list(range(1, N)) + list(range(N - 1))
    edge_index = torch.tensor([src, dst], dtype=torch.long).to(device)

    # Cyclical time encoding as node features
    sin_h = np.sin(2 * np.pi * time_of_day / 24.0)
    cos_h = np.cos(2 * np.pi * time_of_day / 24.0)
    sin_d = np.sin(2 * np.pi * day_of_week / 7.0)
    cos_d = np.cos(2 * np.pi * day_of_week / 7.0)
    # Baseline peak intensity per zone (random but stable for a given time)
    peak = 0.5 + 0.4 * np.sin(2 * np.pi * (np.arange(N) / N + time_of_day / 24.0))

    x = torch.tensor(
        np.stack([
            peak,
            np.full(N, sin_h),
            np.full(N, cos_h),
            np.full(N, sin_d),
            np.full(N, cos_d),
        ], axis=1),
        dtype=torch.float,
    ).to(device)

    return Data(x=x, edge_index=edge_index)


def predict_od_matrix(time_of_day: int, day_of_week: int) -> np.ndarray:
    """
    Run the ST-GNN model to produce a (NUM_ZONES × NUM_ZONES) OD matrix.

    The model predicts per-zone outbound volume. To build a full OD matrix,
    the predicted outbound volumes from each zone are distributed to
    destination zones using a gravity model (proportional to predicted inflow).
    """
    data = build_dummy_graph(time_of_day, day_of_week)

    with torch.no_grad():
        zone_volumes = model(data).squeeze().cpu().numpy()   # (N,)

    # Gravity model: OD[i][j] ∝ outflow[i] × inflow[j]
    total = zone_volumes.sum() + 1e-6
    outflow = zone_volumes / total
    inflow  = zone_volumes / total

    od = np.outer(outflow, inflow)                  # (N, N)
    # Self-demand is zero
    np.fill_diagonal(od, 0.0)
    # Scale to realistic vehicle counts per 15-minute slot
    od = od * 500.0

    return od


# ─── Endpoints ────────────────────────────────────────────────────────────────

@app.post("/predict/od-matrix", response_model=ODPredictResponse)
async def predict_od(req: ODPredictRequest):
    """
    Predict the Origin-Destination demand matrix for the given time context.
    Used by the simulation-engine before each SUMO fast-forward step.
    """
    od_matrix = predict_od_matrix(req.time_of_day, req.day_of_week)
    return ODPredictResponse(
        od_matrix=od_matrix.round(4).tolist(),
        zones=NUM_ZONES,
        generated_at=datetime.datetime.utcnow().isoformat() + "Z",
    )


@app.get("/health")
async def health():
    return {
        "status":       "ok",
        "service":      "ai-predictor",
        "device":       str(device),
        "weights_loaded": Path(WEIGHTS_PATH).exists(),
        "zones":        NUM_ZONES,
    }


# ─── Entry-point ──────────────────────────────────────────────────────────────
if __name__ == "__main__":
    uvicorn.run("main:app", host="0.0.0.0", port=8001, reload=False)
