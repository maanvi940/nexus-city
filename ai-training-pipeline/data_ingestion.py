"""
ai-training-pipeline/data_ingestion.py
=======================================
Data ingestion and graph construction module for the NCR-Nexus ST-GNN.

PURPOSE
-------
This module is the enterprise data bridge between raw Indian government
traffic datasets and the PyTorch Geometric format expected by the
TrafficSTGNN model.

SUPPORTED DATA SOURCES
-----------------------
1. **MoRTH FASTag Volume Data**
   Ministry of Road Transport & Highways publishes daily FASTag transaction
   volumes at tolls across national highways in India. Each row records the
   number of vehicles crossing a specific toll plaza per hour, along with
   vehicle class (car, truck, bus, etc.).
   Portal: https://data.gov.in (search "NHAI FASTag")

2. **DIVA – Dataset for Indian Vehicular Traffic Analysis**
   A curated dataset containing GPS trajectories, intersection counts, and
   turning-movement matrices for Indian urban road networks.
   Useful for seeding Origin-Destination (OD) matrices which the
   simulation-engine uses for realistic vehicle loading.

PRODUCTION WORKFLOW
--------------------
    raw CSV  →  load_morth_fastag_data()
             →  build_graph_data()
             →  torch_geometric.data.Data
             →  DataLoader  →  model.train()

AUTHOR: NCR-Nexus Engineering Team
"""

import logging
from pathlib import Path
from typing import List, Tuple, Optional

import numpy as np
import pandas as pd
import torch
from torch_geometric.data import Data, Dataset

log = logging.getLogger(__name__)

# ─── Constants ───────────────────────────────────────────────────────────────
# Number of historical time-steps fed to the GRU (each step = 15 minutes)
HISTORY_STEPS = 12
# Number of feature dimensions per node
#   [volume_count, avg_speed_kph, congestion_ratio, hour_of_day, day_of_week]
NODE_FEATURE_DIM = 5


# ─── Data Loading ────────────────────────────────────────────────────────────

def load_morth_fastag_data(csv_path: str) -> pd.DataFrame:
    """
    Load and normalise a MoRTH FASTag volume CSV file.

    The MoRTH open-data portal exports CSVs with the following schema
    (actual column names may vary by release year):

        toll_plaza_id | timestamp | vehicle_class | vehicle_count | plaza_lat | plaza_lon

    This function reads the CSV, renames columns to a canonical schema,
    converts timestamps, and returns a clean DataFrame ready for graph
    construction.

    For the hackathon MVP a simulated dataset with realistic Noida/Ghaziabad
    toll volumes is generated automatically when ``csv_path`` does not exist.

    Parameters
    ----------
    csv_path : str
        Absolute or relative path to the MoRTH FASTag CSV file.

    Returns
    -------
    pd.DataFrame
        Canonical DataFrame with columns:
        ``node_id``, ``timestamp``, ``volume``, ``avg_speed_kph``,
        ``congestion_ratio``, ``lat``, ``lon``.
    """
    path = Path(csv_path)

    if path.exists():
        log.info(f"Loading MoRTH FASTag data from {path} …")
        raw = pd.read_csv(path, parse_dates=["timestamp"])

        # Rename to canonical schema (adjust mappings to match real export)
        column_map = {
            "toll_plaza_id": "node_id",
            "vehicle_count": "volume",
            "plaza_lat":     "lat",
            "plaza_lon":     "lon",
        }
        raw = raw.rename(columns=column_map)

        # Derive congestion_ratio: volume / theoretical_capacity (1200 veh/h per lane)
        if "congestion_ratio" not in raw.columns:
            raw["congestion_ratio"] = (raw["volume"] / 1200.0).clip(0.0, 1.0)
        if "avg_speed_kph" not in raw.columns:
            # Approximate speed from congestion using Greenshields model
            raw["avg_speed_kph"] = 60.0 * (1.0 - raw["congestion_ratio"])

        return raw[["node_id", "timestamp", "volume", "avg_speed_kph", "congestion_ratio", "lat", "lon"]]

    else:
        log.warning(
            f"CSV not found at {path}. "
            "Generating synthetic Noida/Ghaziabad FASTag data for MVP demo …"
        )
        return _generate_synthetic_fastag_data()


def _generate_synthetic_fastag_data(
    num_nodes: int = 120,
    num_hours: int = 168,        # 1 week of hourly data
    seed: int = 42,
) -> pd.DataFrame:
    """
    Generate a synthetic FASTag dataset that mimics realistic Noida/Ghaziabad
    traffic patterns: morning peak (8–10 AM), evening peak (5–8 PM), and
    subdued weekend flows.

    Parameters
    ----------
    num_nodes : int
        Number of simulated toll/junction nodes in the network.
    num_hours : int
        Number of hourly time-steps to generate.
    seed : int
        Random seed for reproducibility.

    Returns
    -------
    pd.DataFrame
        Synthetic FASTag DataFrame in canonical schema.
    """
    rng = np.random.default_rng(seed)
    records = []

    # Approximate bounding box for Noida + Ghaziabad
    lat_range = (28.55, 28.72)
    lon_range = (77.30, 77.55)

    node_lats = rng.uniform(*lat_range, num_nodes)
    node_lons = rng.uniform(*lon_range, num_nodes)

    base_time = pd.Timestamp("2024-01-01 00:00:00")

    for hour_idx in range(num_hours):
        ts = base_time + pd.Timedelta(hours=hour_idx)
        hour = ts.hour
        is_weekend = ts.dayofweek >= 5  # Saturday / Sunday

        # Hour-of-day multiplier (realistic Indian urban peak pattern)
        peak_am = np.exp(-((hour - 9) ** 2) / 4.0)   # 9 AM peak
        peak_pm = np.exp(-((hour - 18) ** 2) / 6.0)  # 6 PM peak
        hourly_factor = 0.3 + 0.7 * (peak_am + peak_pm)
        if is_weekend:
            hourly_factor *= 0.65

        for node_id in range(num_nodes):
            volume = int(rng.poisson(300 * hourly_factor))
            congestion = min(volume / 1200.0, 1.0)
            speed = 60.0 * (1.0 - congestion) + rng.normal(0, 3)

            records.append({
                "node_id":           node_id,
                "timestamp":         ts,
                "volume":            volume,
                "avg_speed_kph":     max(5.0, speed),
                "congestion_ratio":  round(congestion, 4),
                "lat":               node_lats[node_id],
                "lon":               node_lons[node_id],
            })

    return pd.DataFrame(records)


# ─── Graph Construction ───────────────────────────────────────────────────────

def build_graph_data(
    nodes: pd.DataFrame,
    edges: List[Tuple[int, int]],
    volumes: Optional[np.ndarray] = None,
    targets: Optional[np.ndarray] = None,
) -> Data:
    """
    Convert tabular road-network data into a ``torch_geometric.data.Data``
    object for use with the TrafficSTGNN model.

    This function is the critical bridge between the PostGIS road_edges /
    road_nodes tables (or raw CSV data) and the graph learning framework.

    Parameters
    ----------
    nodes : pd.DataFrame
        One row per graph node (road intersection). Must contain columns:
        ``node_id``, ``volume``, ``avg_speed_kph``, ``congestion_ratio``.
        Optionally ``lat`` and ``lon`` for positional encodings.

    edges : list of (int, int) tuples
        Source-target pairs (u, v) representing directed road edges.
        These correspond to ``road_edges.u`` and ``road_edges.v`` from PostGIS.

    volumes : np.ndarray, optional
        Shape ``(T, N)`` — T historical time-steps × N nodes — traffic
        volume observations. When provided, node features ``x`` will include
        the full temporal window expected by the GRU. When None, only the
        current snapshot features are used.

    targets : np.ndarray, optional
        Shape ``(N,)`` — ground-truth traffic volume for the next time-step
        (the quantity the model is trained to predict).

    Returns
    -------
    torch_geometric.data.Data
        Graph data object with:
        - ``x``          : Node feature matrix, shape ``[N, NODE_FEATURE_DIM]``
        - ``edge_index`` : COO edge index, shape ``[2, E]``
        - ``y``          : Target labels, shape ``[N, 1]`` (if targets provided)
        - ``pos``        : Node lat/lon positions, shape ``[N, 2]`` (if available)

    Example
    -------
    >>> df = load_morth_fastag_data("fastag_noida_jan2024.csv")
    >>> # Build edge list from PostGIS road_edges table
    >>> edge_list = [(0, 1), (1, 2), (0, 3), ...]
    >>> graph = build_graph_data(nodes=df.iloc[-1:], edges=edge_list)
    >>> print(graph)
    Data(x=[120, 5], edge_index=[2, 140])
    """
    n_nodes = len(nodes)

    # ── Node features ─────────────────────────────────────────────────────
    # Feature vector per node:
    #   [volume_norm, avg_speed_norm, congestion_ratio, sin(hour), cos(hour)]
    if volumes is not None:
        # Temporal snapshot: use the latest time-step as the feature source
        current_vol = volumes[-1]   # shape: (N,)
    else:
        current_vol = nodes["volume"].values.astype(np.float32)

    max_vol = max(current_vol.max(), 1.0)
    vol_norm   = (current_vol / max_vol).astype(np.float32)
    speed_norm = (nodes["avg_speed_kph"].values / 120.0).astype(np.float32)   # normalised to 120 km/h
    cong       = nodes["congestion_ratio"].values.astype(np.float32)

    # Cyclical time encoding (hour of day from timestamp if available)
    if "timestamp" in nodes.columns:
        hour = nodes["timestamp"].dt.hour.values.astype(np.float32)
    else:
        hour = np.zeros(n_nodes, dtype=np.float32)
    sin_h = np.sin(2 * np.pi * hour / 24.0).astype(np.float32)
    cos_h = np.cos(2 * np.pi * hour / 24.0).astype(np.float32)

    x = np.stack([vol_norm, speed_norm, cong, sin_h, cos_h], axis=1)   # (N, 5)
    x_tensor = torch.tensor(x, dtype=torch.float)

    # ── Edge index ────────────────────────────────────────────────────────
    if len(edges) > 0:
        src, dst = zip(*edges)
        edge_index = torch.tensor([list(src), list(dst)], dtype=torch.long)
    else:
        edge_index = torch.zeros((2, 0), dtype=torch.long)

    # ── Target labels ─────────────────────────────────────────────────────
    y_tensor = None
    if targets is not None:
        y_tensor = torch.tensor(targets.astype(np.float32), dtype=torch.float).unsqueeze(1)

    # ── Positional encoding (lat/lon) ─────────────────────────────────────
    pos_tensor = None
    if "lat" in nodes.columns and "lon" in nodes.columns:
        pos = nodes[["lat", "lon"]].values.astype(np.float32)
        pos_tensor = torch.tensor(pos, dtype=torch.float)

    data = Data(x=x_tensor, edge_index=edge_index)
    if y_tensor is not None:
        data.y = y_tensor
    if pos_tensor is not None:
        data.pos = pos_tensor

    log.info(
        f"Graph built: {n_nodes} nodes, {edge_index.shape[1]} edges, "
        f"feature_dim={NODE_FEATURE_DIM}"
    )
    return data


# ─── Dataset Wrapper (for DataLoader) ────────────────────────────────────────

class NCRTemporalDataset(Dataset):
    """
    Sliding-window temporal graph dataset.

    For each valid time-step t in the traffic volume time-series,
    creates one ``Data`` sample where:
      - ``x``  = node features derived from the window [t-HISTORY_STEPS : t]
      - ``y``  = ground-truth volume at time t+1 (next-step prediction target)

    This implements the standard ST-GNN training paradigm:
    observe T historical states → predict next state.

    Parameters
    ----------
    df : pd.DataFrame
        Canonical FASTag DataFrame (output of ``load_morth_fastag_data``).
    edges : list of (int, int)
        Road network edge list.
    history_steps : int
        Number of historical time-steps in each input window.
    """

    def __init__(self, df: pd.DataFrame, edges: List[Tuple[int, int]], history_steps: int = HISTORY_STEPS):
        super().__init__()
        self.edges = edges
        self.history_steps = history_steps

        # Pivot: rows = timestamps, cols = node_ids
        self.volume_matrix = (
            df.pivot_table(index="timestamp", columns="node_id", values="volume")
            .sort_index()
            .values
            .astype(np.float32)
        )   # shape: (T, N)

        # Keep a representative node-level DataFrame (last snapshot)
        self.nodes_df = df.groupby("node_id").last().reset_index()
        self.T, self.N = self.volume_matrix.shape

    def len(self) -> int:
        return max(0, self.T - self.history_steps - 1)

    def get(self, idx: int) -> Data:
        window  = self.volume_matrix[idx : idx + self.history_steps]   # (H, N)
        target  = self.volume_matrix[idx + self.history_steps]         # (N,)
        snapshot_df = self.nodes_df.copy()
        snapshot_df["volume"]           = window[-1]
        snapshot_df["congestion_ratio"] = (window[-1] / 1200.0).clip(0.0, 1.0)
        snapshot_df["avg_speed_kph"]    = 60.0 * (1.0 - snapshot_df["congestion_ratio"])
        return build_graph_data(
            nodes=snapshot_df,
            edges=self.edges,
            volumes=window,
            targets=target,
        )


# ─── Quick smoke-test ─────────────────────────────────────────────────────────
if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    df = load_morth_fastag_data("nonexistent.csv")     # triggers synthetic generation
    edges = [(i, i + 1) for i in range(len(df["node_id"].unique()) - 1)]
    dataset = NCRTemporalDataset(df, edges)
    sample = dataset.get(0)
    print(f"Sample graph: {sample}")
    print(f"x shape: {sample.x.shape} | edge_index shape: {sample.edge_index.shape} | y shape: {sample.y.shape}")
