"""
ai-training-pipeline/train.py
==============================
Production-ready training loop for the NCR-Nexus ST-GNN.

USAGE
-----
    # With synthetic data (MVP / CI smoke-test):
    python train.py

    # With real MoRTH FASTag CSV:
    python train.py --data path/to/fastag_noida.csv --epochs 100

    # Resume from checkpoint:
    python train.py --data path/to/fastag_noida.csv --resume checkpoint_epoch_50.pt

OUTPUTS
-------
    production_weights.pt     — Final trained model weights (torch.save)
    checkpoint_epoch_N.pt     — Per-epoch checkpoints (saved every CHECKPOINT_EVERY epochs)
    training_log.csv          — Epoch-level train/val loss log
"""

import argparse
import csv
import logging
import time
from pathlib import Path
from typing import Optional, Tuple

import torch
import torch.nn as nn
from torch.optim import Adam
from torch.optim.lr_scheduler import CosineAnnealingLR
from torch_geometric.loader import DataLoader

from data_ingestion import load_morth_fastag_data, NCRTemporalDataset
from model import TrafficSTGNN

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger(__name__)

# ─── Hyper-parameters (override via CLI args) ─────────────────────────────────
DEFAULT_EPOCHS          = 50
DEFAULT_BATCH_SIZE      = 16
DEFAULT_LEARNING_RATE   = 1e-3
DEFAULT_HIDDEN_DIM      = 64
DEFAULT_GRU_LAYERS      = 2
DEFAULT_HISTORY_STEPS   = 12      # 12 × 15-min slots = 3 hours of history
DEFAULT_DROPOUT         = 0.2
VALIDATION_SPLIT        = 0.15    # 15 % of samples held out for validation
CHECKPOINT_EVERY        = 10      # save a checkpoint every N epochs
WEIGHT_OUTPUT_PATH      = "production_weights.pt"
LOG_OUTPUT_PATH         = "training_log.csv"


# ─── Training helpers ─────────────────────────────────────────────────────────

def build_edge_list_from_df(df) -> list:
    """
    Build a minimal sequential edge list for the synthetic dataset.
    In production this is replaced by the actual road_edges from PostGIS:

        SELECT u, v FROM road_edges ORDER BY id;
    """
    n = df["node_id"].nunique()
    # Simple chain graph as placeholder topology
    return [(i, i + 1) for i in range(n - 1)] + [(i + 1, i) for i in range(n - 1)]


def split_dataset(dataset, val_fraction: float) -> Tuple:
    """Time-aware train/validation split (no shuffle — preserves temporal order)."""
    n_total = len(dataset)
    n_val   = max(1, int(n_total * val_fraction))
    n_train = n_total - n_val
    return dataset[:n_train], dataset[n_train:]


def train_one_epoch(
    model: TrafficSTGNN,
    loader: DataLoader,
    optimizer: Adam,
    criterion: nn.MSELoss,
    device: torch.device,
) -> float:
    """Run one full pass over the training DataLoader. Returns mean MSE loss."""
    model.train()
    total_loss = 0.0
    n_batches  = 0

    for batch in loader:
        batch = batch.to(device)
        optimizer.zero_grad()

        # Forward pass
        predictions = model(batch)         # (N_batch, 1)
        targets     = batch.y              # (N_batch, 1)

        loss = criterion(predictions, targets)
        loss.backward()

        # Gradient clipping — stabilises GRU training on sparse graph data
        nn.utils.clip_grad_norm_(model.parameters(), max_norm=1.0)

        optimizer.step()

        total_loss += loss.item()
        n_batches  += 1

    return total_loss / max(n_batches, 1)


@torch.no_grad()
def evaluate(
    model: TrafficSTGNN,
    loader: DataLoader,
    criterion: nn.MSELoss,
    device: torch.device,
) -> float:
    """Evaluate model on a DataLoader. Returns mean MSE loss."""
    model.eval()
    total_loss = 0.0
    n_batches  = 0

    for batch in loader:
        batch = batch.to(device)
        predictions = model(batch)
        loss = criterion(predictions, batch.y)
        total_loss += loss.item()
        n_batches  += 1

    return total_loss / max(n_batches, 1)


def save_checkpoint(model: TrafficSTGNN, optimizer: Adam, epoch: int, val_loss: float, path: str):
    """Save training checkpoint including optimiser state for resumability."""
    torch.save(
        {
            "epoch":      epoch,
            "model_state_dict":     model.state_dict(),
            "optimizer_state_dict": optimizer.state_dict(),
            "val_loss":   val_loss,
        },
        path,
    )
    log.info(f"  ✓ Checkpoint saved → {path}")


def load_checkpoint(
    path: str,
    model: TrafficSTGNN,
    optimizer: Optional[Adam] = None,
) -> int:
    """Load checkpoint. Returns the epoch number to resume from."""
    ckpt = torch.load(path, map_location="cpu")
    model.load_state_dict(ckpt["model_state_dict"])
    if optimizer is not None and "optimizer_state_dict" in ckpt:
        optimizer.load_state_dict(ckpt["optimizer_state_dict"])
    start_epoch = ckpt.get("epoch", 0) + 1
    log.info(f"Resumed from {path} at epoch {start_epoch}, val_loss={ckpt.get('val_loss', 'N/A'):.6f}")
    return start_epoch


# ─── Main training entry-point ────────────────────────────────────────────────

def main(args):
    # ── Device selection ──────────────────────────────────────────────────
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    log.info(f"Training on: {device}")
    if device.type == "cuda":
        log.info(f"GPU: {torch.cuda.get_device_name(0)}")

    # ── Data loading ──────────────────────────────────────────────────────
    log.info("Loading traffic data …")
    df     = load_morth_fastag_data(args.data)
    edges  = build_edge_list_from_df(df)

    full_dataset = NCRTemporalDataset(df, edges, history_steps=args.history_steps)
    train_ds, val_ds = split_dataset(full_dataset, VALIDATION_SPLIT)

    log.info(f"Dataset  →  train: {len(train_ds)} samples  |  val: {len(val_ds)} samples")

    train_loader = DataLoader(train_ds, batch_size=args.batch_size, shuffle=True,  num_workers=0)
    val_loader   = DataLoader(val_ds,   batch_size=args.batch_size, shuffle=False, num_workers=0)

    # ── Model, optimiser, scheduler, loss ─────────────────────────────────
    model = TrafficSTGNN(
        node_features=5,
        hidden_dim=args.hidden_dim,
        gru_layers=args.gru_layers,
        dropout=DEFAULT_DROPOUT,
        history_steps=args.history_steps,
    ).to(device)

    total_params = sum(p.numel() for p in model.parameters() if p.requires_grad)
    log.info(f"Model parameters: {total_params:,}")

    optimizer = Adam(model.parameters(), lr=args.lr, weight_decay=1e-4)
    scheduler = CosineAnnealingLR(optimizer, T_max=args.epochs, eta_min=1e-6)
    criterion = nn.MSELoss()

    # ── Resume from checkpoint if requested ───────────────────────────────
    start_epoch = 1
    if args.resume and Path(args.resume).exists():
        start_epoch = load_checkpoint(args.resume, model, optimizer)

    # ── Training loop ─────────────────────────────────────────────────────
    best_val_loss = float("inf")
    log_rows = []

    log.info("=" * 60)
    log.info(f"Starting training  │  epochs={args.epochs}  │  lr={args.lr}")
    log.info("=" * 60)

    for epoch in range(start_epoch, args.epochs + 1):
        t_start = time.time()

        # ── Forward + backward pass ────────────────────────────────────
        train_loss = train_one_epoch(model, train_loader, optimizer, criterion, device)
        val_loss   = evaluate(model, val_loader, criterion, device)
        scheduler.step()

        elapsed = time.time() - t_start
        current_lr = scheduler.get_last_lr()[0]

        log.info(
            f"Epoch {epoch:>4d}/{args.epochs}  │  "
            f"train_loss={train_loss:.6f}  │  "
            f"val_loss={val_loss:.6f}  │  "
            f"lr={current_lr:.2e}  │  "
            f"{elapsed:.1f}s"
        )

        log_rows.append({
            "epoch":      epoch,
            "train_loss": round(train_loss, 8),
            "val_loss":   round(val_loss,   8),
            "lr":         round(current_lr,  8),
            "elapsed_s":  round(elapsed,     2),
        })

        # ── Checkpoint: best model ─────────────────────────────────────
        if val_loss < best_val_loss:
            best_val_loss = val_loss
            save_checkpoint(model, optimizer, epoch, val_loss, "best_model.pt")
            log.info(f"  ★ New best val_loss: {best_val_loss:.6f}")

        # ── Checkpoint: periodic ──────────────────────────────────────
        if epoch % CHECKPOINT_EVERY == 0:
            save_checkpoint(model, optimizer, epoch, val_loss, f"checkpoint_epoch_{epoch:04d}.pt")

    # ── Save final production weights ─────────────────────────────────────
    log.info("=" * 60)
    log.info(f"Training complete. Best val_loss: {best_val_loss:.6f}")
    torch.save(model.state_dict(), WEIGHT_OUTPUT_PATH)
    log.info(f"Production weights saved → {WEIGHT_OUTPUT_PATH}")

    # ── Write training log CSV ────────────────────────────────────────────
    with open(LOG_OUTPUT_PATH, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=log_rows[0].keys())
        writer.writeheader()
        writer.writerows(log_rows)
    log.info(f"Training log written → {LOG_OUTPUT_PATH}")


# ─── CLI argument parser ──────────────────────────────────────────────────────

def parse_args():
    parser = argparse.ArgumentParser(
        description="NCR-Nexus ST-GNN Training Pipeline",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--data", type=str, default="nonexistent.csv",
        help="Path to MoRTH FASTag CSV. If file is absent, synthetic data is used."
    )
    parser.add_argument("--epochs",        type=int,   default=DEFAULT_EPOCHS)
    parser.add_argument("--batch-size",    type=int,   default=DEFAULT_BATCH_SIZE)
    parser.add_argument("--lr",            type=float, default=DEFAULT_LEARNING_RATE)
    parser.add_argument("--hidden-dim",    type=int,   default=DEFAULT_HIDDEN_DIM)
    parser.add_argument("--gru-layers",    type=int,   default=DEFAULT_GRU_LAYERS)
    parser.add_argument("--history-steps", type=int,   default=DEFAULT_HISTORY_STEPS)
    parser.add_argument("--resume",        type=str,   default=None,
                        help="Path to checkpoint .pt file to resume from.")
    return parser.parse_args()


if __name__ == "__main__":
    main(parse_args())
