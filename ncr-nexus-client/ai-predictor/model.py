"""
ai-predictor/model.py
======================
Shared ST-GNN model definition for the ai-predictor microservice.
This is a copy of ai-training-pipeline/model.py — kept in sync so
the predictor can load weights produced by the training pipeline.

DO NOT modify this file independently — changes must be mirrored
in ai-training-pipeline/model.py and vice versa.
"""

import torch
import torch.nn as nn
import torch.nn.functional as F
from torch_geometric.nn import GCNConv, BatchNorm


class SpatialBlock(nn.Module):
    def __init__(self, in_channels: int, hidden_dim: int, dropout: float = 0.2):
        super().__init__()
        self.conv1   = GCNConv(in_channels, hidden_dim)
        self.bn1     = BatchNorm(hidden_dim)
        self.conv2   = GCNConv(hidden_dim, hidden_dim)
        self.bn2     = BatchNorm(hidden_dim)
        self.dropout = dropout

    def forward(self, x, edge_index):
        x = F.relu(self.bn1(self.conv1(x, edge_index)))
        x = F.dropout(x, p=self.dropout, training=self.training)
        x = F.relu(self.bn2(self.conv2(x, edge_index)))
        return x


class TrafficSTGNN(nn.Module):
    """Spatial-Temporal GNN — see ai-training-pipeline/model.py for full docstring."""

    def __init__(
        self,
        node_features: int = 5,
        hidden_dim:    int = 64,
        gru_layers:    int = 2,
        dropout:       float = 0.2,
        history_steps: int = 12,
    ):
        super().__init__()
        self.history_steps = history_steps
        self.hidden_dim    = hidden_dim

        self.spatial = SpatialBlock(node_features, hidden_dim, dropout)
        self.gru     = nn.GRU(
            input_size=hidden_dim,
            hidden_size=hidden_dim,
            num_layers=gru_layers,
            batch_first=False,
            dropout=dropout if gru_layers > 1 else 0.0,
        )
        self.head = nn.Sequential(
            nn.Linear(hidden_dim, hidden_dim // 2),
            nn.ReLU(),
            nn.Dropout(dropout),
            nn.Linear(hidden_dim // 2, 1),
            nn.Sigmoid(),
        )

    def forward(self, data) -> torch.Tensor:
        edge_index = data.edge_index
        spatial_emb = self.spatial(data.x, edge_index).unsqueeze(0)  # (1, N, H)
        gru_out, _ = self.gru(spatial_emb)
        return self.head(gru_out[-1])   # (N, 1)
