"""
ai-training-pipeline/model.py
==============================
Spatial-Temporal Graph Neural Network (ST-GNN) architecture for
NCR-Nexus Origin-Destination demand prediction.

ARCHITECTURE OVERVIEW
---------------------

                      Road Graph (N nodes, E edges)
                             │
                             ▼
                 ┌─────────────────────────┐
                 │  Spatial Layer          │   Chebyshev GCNConv × 2
                 │  (GCN over road topo)   │   Captures spatial dependency:
                 │                         │   congestion at DND spreads to
                 └──────────┬──────────────┘   Sector 18, then Sector 62.
                            │
                            ▼
                 ┌─────────────────────────┐
                 │  Temporal Layer         │   Gated Recurrent Unit (GRU)
                 │  (GRU over time-steps)  │   Captures temporal dependency:
                 │                         │   morning peak → noon taper
                 └──────────┬──────────────┘   → evening surge pattern.
                            │
                            ▼
                 ┌─────────────────────────┐
                 │  Output Layer           │   Linear(hidden → 1)
                 │  (per-node prediction)  │   Predicts next-step volume
                 └─────────────────────────┘   for each intersection node.

USAGE
-----
    from model import TrafficSTGNN
    model = TrafficSTGNN(node_features=5, hidden_dim=64, gru_layers=2)
    out = model(data)   # data: torch_geometric.data.Data
    # out.shape → (N, 1)  — predicted traffic volume per node

AUTHOR: NCR-Nexus Engineering Team
"""

import torch
import torch.nn as nn
import torch.nn.functional as F
from torch_geometric.nn import GCNConv, BatchNorm


class SpatialBlock(nn.Module):
    """
    Two-layer Graph Convolutional Network block that encodes the
    structural topology of the Noida/Ghaziabad road network.

    Each node (intersection) aggregates features from its 1- and 2-hop
    road neighbours, learning how congestion heat propagates spatially.

    Parameters
    ----------
    in_channels : int
        Number of input node features (NODE_FEATURE_DIM = 5).
    hidden_dim : int
        Size of the intermediate GCN hidden representation.
    dropout : float
        Dropout probability applied after each GCN layer.
    """

    def __init__(self, in_channels: int, hidden_dim: int, dropout: float = 0.2):
        super().__init__()
        self.conv1 = GCNConv(in_channels, hidden_dim)
        self.bn1   = BatchNorm(hidden_dim)
        self.conv2 = GCNConv(hidden_dim, hidden_dim)
        self.bn2   = BatchNorm(hidden_dim)
        self.dropout = dropout

    def forward(self, x: torch.Tensor, edge_index: torch.Tensor) -> torch.Tensor:
        """
        Parameters
        ----------
        x : torch.Tensor, shape (N, F)
            Node feature matrix.
        edge_index : torch.Tensor, shape (2, E)
            COO edge connectivity.

        Returns
        -------
        torch.Tensor, shape (N, hidden_dim)
        """
        # Layer 1
        x = self.conv1(x, edge_index)
        x = self.bn1(x)
        x = F.relu(x)
        x = F.dropout(x, p=self.dropout, training=self.training)

        # Layer 2
        x = self.conv2(x, edge_index)
        x = self.bn2(x)
        x = F.relu(x)
        return x


class TrafficSTGNN(nn.Module):
    """
    Spatial-Temporal Graph Neural Network for Indian urban traffic demand
    prediction (NCR-Nexus ST-GNN).

    The model follows a two-stage encode-predict pipeline:
      1. **Spatial encoding** via stacked GCNConv layers — each node
         aggregates information from its road-network neighbours.
      2. **Temporal modelling** via a multi-layer GRU — the sequence of
         spatial embeddings across T historical time-steps is passed through
         a GRU to capture peak-hour patterns and queue buildup dynamics.
      3. **Regression head** — a linear layer projects the GRU hidden state
         to a scalar predicted volume per node for the next time-step.

    The model is designed to consume the data format emitted by
    ``data_ingestion.NCRTemporalDataset``, where each ``Data`` object
    represents one sliding window of T=12 historical snapshots (3 hours
    of 15-minute slots).

    Parameters
    ----------
    node_features : int
        Dimensionality of per-node input features (default: 5).
        [volume_norm, speed_norm, congestion_ratio, sin_hour, cos_hour]
    hidden_dim : int
        Width of the GCN and GRU hidden layers (default: 64).
    gru_layers : int
        Number of stacked GRU layers in the temporal encoder (default: 2).
    dropout : float
        Dropout applied inside SpatialBlock (default: 0.2).
    history_steps : int
        Number of historical time-steps the model is unrolled over.
        Must match ``NCRTemporalDataset.history_steps``.

    Inputs
    ------
    data : torch_geometric.data.Data
        Batched graph with:
        - ``data.x``          : (N, node_features) — current snapshot features
        - ``data.edge_index`` : (2, E)             — COO edge index
        - ``data.x_seq``      : (T, N, node_features) — optional full history
          (if provided, GRU is unrolled over the full window; otherwise the
          spatial embedding of the single snapshot is used as the GRU input)

    Returns
    -------
    torch.Tensor, shape (N, 1)
        Predicted traffic volume at each node for the next time-step.
        Values are in the normalised [0, 1] range; multiply by the observed
        max volume to recover vehicle counts.
    """

    def __init__(
        self,
        node_features: int = 5,
        hidden_dim: int = 64,
        gru_layers: int = 2,
        dropout: float = 0.2,
        history_steps: int = 12,
    ):
        super().__init__()
        self.history_steps = history_steps
        self.hidden_dim    = hidden_dim

        # ── Spatial Encoder ─────────────────────────────────────────────
        self.spatial = SpatialBlock(node_features, hidden_dim, dropout)

        # ── Temporal Encoder ────────────────────────────────────────────
        # Input to GRU: spatial embedding of each historical snapshot
        # GRU hidden state: captures traffic build-up patterns over time
        self.gru = nn.GRU(
            input_size=hidden_dim,
            hidden_size=hidden_dim,
            num_layers=gru_layers,
            batch_first=False,      # input shape: (T, N, hidden_dim)
            dropout=dropout if gru_layers > 1 else 0.0,
        )

        # ── Regression Head ─────────────────────────────────────────────
        self.head = nn.Sequential(
            nn.Linear(hidden_dim, hidden_dim // 2),
            nn.ReLU(),
            nn.Dropout(dropout),
            nn.Linear(hidden_dim // 2, 1),
            nn.Sigmoid(),           # output ∈ [0, 1] (normalised volume)
        )

        # Weight initialisation
        self._init_weights()

    def _init_weights(self):
        """Kaiming initialisation for linear layers; orthogonal for GRU."""
        for name, param in self.named_parameters():
            if "weight_ih" in name or "weight_hh" in name:
                nn.init.orthogonal_(param)
            elif "bias" in name:
                nn.init.zeros_(param)
        for module in self.head.modules():
            if isinstance(module, nn.Linear):
                nn.init.kaiming_normal_(module.weight, nonlinearity="relu")

    def forward(self, data) -> torch.Tensor:
        """
        Forward pass.

        If ``data.x_seq`` exists (shape: T × N × F), each snapshot is passed
        through the SpatialBlock before the GRU unroll, giving the full
        spatial-temporal treatment.

        If only ``data.x`` exists (shape: N × F), the single snapshot is
        embedded spatially and presented as a single GRU time-step
        (inference / real-time mode).
        """
        edge_index = data.edge_index

        if hasattr(data, "x_seq") and data.x_seq is not None:
            # ── Full temporal window (training mode) ───────────────────
            # data.x_seq: (T, N, F)
            T, N, F = data.x_seq.shape
            # Flatten time into batch dimension for GCN, then unflatten
            x_flat = data.x_seq.view(T * N, F)
            # Repeat edge_index for each time-step
            edge_index_rep = edge_index.repeat(1, T) + \
                torch.arange(T, device=edge_index.device).repeat_interleave(edge_index.shape[1]) * N
            spatial_emb = self.spatial(x_flat, edge_index_rep)   # (T*N, H)
            spatial_emb = spatial_emb.view(T, N, self.hidden_dim)  # (T, N, H)
        else:
            # ── Single snapshot (inference / demo mode) ────────────────
            spatial_emb = self.spatial(data.x, edge_index)        # (N, H)
            spatial_emb = spatial_emb.unsqueeze(0)                 # (1, N, H)

        # ── Temporal encoding ──────────────────────────────────────────
        # gru_out: (T, N, hidden_dim) — all step outputs
        # h_n:     (gru_layers, N, hidden_dim) — final hidden state
        gru_out, h_n = self.gru(spatial_emb)

        # Use the last time-step output for prediction
        last_hidden = gru_out[-1]   # (N, hidden_dim)

        # ── Regression head ───────────────────────────────────────────
        out = self.head(last_hidden)   # (N, 1)
        return out


# ─── Quick smoke-test ─────────────────────────────────────────────────────────
if __name__ == "__main__":
    from torch_geometric.data import Data as TGData

    N = 50    # nodes
    E = 80    # edges
    T = 12    # history steps
    F = 5     # features

    # Simulated single-snapshot graph
    dummy_data = TGData(
        x=torch.randn(N, F),
        edge_index=torch.randint(0, N, (2, E)),
    )
    model = TrafficSTGNN(node_features=F, hidden_dim=64, gru_layers=2)
    model.eval()
    with torch.no_grad():
        out = model(dummy_data)
    print(f"Single-snapshot output shape: {out.shape}")   # Expected: (50, 1)

    # Simulated full temporal window
    dummy_data.x_seq = torch.randn(T, N, F)
    with torch.no_grad():
        out_seq = model(dummy_data)
    print(f"Temporal-window output shape: {out_seq.shape}")  # Expected: (50, 1)
    print(f"Total trainable parameters: {sum(p.numel() for p in model.parameters()):,}")
