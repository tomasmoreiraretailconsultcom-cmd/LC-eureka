"""Multi-task PyTorch trainer for the black-box FiLM-LSTM model with private physics-informed loss."""

import contextlib
import json
from pathlib import Path
import time
from typing import Dict, Iterator, Optional, Tuple
import numpy as np
import torch
import torch.nn.functional as F
from torch.utils.data import Dataset

from obfuscation.common.catalog import (
    NORM_ACIDITY,
    NORM_BRIX,
    NORM_FIRMNESS,
    NORM_MILESTONE_DAYS,
    NORM_QUALITY,
    NORM_TEMP_C,
    PublicCatalog,
)
from obfuscation.model.lstm_model import LifecycleLSTM


class TrajectoryDataset(Dataset):
    """In-memory Dataset backed by a compressed .npz trajectory archive."""

    def __init__(self, npz_path: str | Path) -> None:
        data = np.load(npz_path)
        raw: Dict[str, np.ndarray] = {k: np.asarray(data[k]) for k in data.files}
        n_total = int(raw["fruit_id"].shape[0])

        if "ethylene" in raw:
            eth = raw["ethylene"]
            bad_eth = int((~np.isfinite(eth) | (eth > 500.0)).sum())
            if bad_eth > 0:
                sanitized = np.nan_to_num(eth, nan=0.0, posinf=500.0, neginf=0.0)
                raw["ethylene"] = np.clip(sanitized, 0.0, 500.0).astype(np.float32)
                print(
                    f"[train] Sanitized {bad_eth} overflow/non-finite ethylene entries "
                    f"in {Path(npz_path).name}."
                )

        valid = np.ones(n_total, dtype=bool)
        for arr in raw.values():
            if np.issubdtype(arr.dtype, np.floating):
                nf = ~np.isfinite(arr)
                row_bad = nf.any(axis=tuple(range(1, nf.ndim))) if nf.ndim > 1 else nf
                valid &= ~row_bad

        n_drop = int((~valid).sum())
        if n_drop > 0:
            print(f"[train] Filtered {n_drop}/{n_total} non-finite rows from {Path(npz_path).name}.")
            raw = {k: arr[valid] for k, arr in raw.items()}

        int_keys = {"fruit_id", "stakeholder_id", "mode_id", "pkg_id"}
        self.arrays: Dict[str, torch.Tensor] = {}
        for k, arr in raw.items():
            dtype = torch.long if k in int_keys else torch.float32
            self.arrays[k] = torch.as_tensor(arr, dtype=dtype)
        self.length = self.arrays["fruit_id"].shape[0]

    def __len__(self) -> int:
        return self.length

    def __getitem__(self, idx: int) -> Dict[str, torch.Tensor]:
        return {k: v[idx] for k, v in self.arrays.items()}


class _TensorBatchLoader:
    """Fast in-memory batch slicer over TrajectoryDataset tensors (avoids per-sample DataLoader collation)."""

    def __init__(self, dataset: TrajectoryDataset, batch_size: int, shuffle: bool = False) -> None:
        self.dataset = dataset
        self.batch_size = batch_size
        self.shuffle = shuffle

    def __len__(self) -> int:
        return (self.dataset.length + self.batch_size - 1) // self.batch_size

    def __iter__(self) -> Iterator[Dict[str, torch.Tensor]]:
        n = self.dataset.length
        arrays = self.dataset.arrays
        if self.shuffle:
            perm = torch.randperm(n)
            for start in range(0, n, self.batch_size):
                idx = perm[start : start + self.batch_size]
                yield {k: v[idx] for k, v in arrays.items()}
        else:
            for start in range(0, n, self.batch_size):
                end = start + self.batch_size
                yield {k: v[start:end] for k, v in arrays.items()}


def select_device() -> torch.device:
    if torch.cuda.is_available():
        return torch.device("cuda")
    if hasattr(torch, "xpu") and torch.xpu.is_available():
        return torch.device("xpu")
    if hasattr(torch.backends, "mps") and torch.backends.mps.is_available():
        return torch.device("mps")
    return torch.device("cpu")


def _device_description(device: torch.device) -> str:
    if device.type == "xpu":
        return f"xpu ({torch.xpu.get_device_name(0)})"
    if device.type == "cuda":
        return f"cuda ({torch.cuda.get_device_name(0)})"
    return str(device)


def _masked_huber(
    pred: torch.Tensor,
    target: torch.Tensor,
    mask: torch.Tensor,
    delta: float,
) -> torch.Tensor:
    steps_per_sample = pred.numel() // mask.numel()
    weighted = F.huber_loss(pred, target, reduction="none", delta=delta) * mask
    return weighted.sum() / torch.clamp(mask.sum() * steps_per_sample, min=1.0)


def compute_multitask_loss(
    preds: Tuple[torch.Tensor, torch.Tensor],
    batch: Dict[str, torch.Tensor],
) -> Tuple[torch.Tensor, Dict[str, float]]:
    seq_out, milestone_out = preds
    ch_q, ch_f, ch_b, ch_a, ch_m, ch_ci, ch_e, ch_tf, ch_ml = [
        seq_out[:, :, i] for i in range(9)
    ]
    logits_mkt = seq_out[:, :, 9]
    logits_alive = seq_out[:, :, 10]

    tgt_q = batch["quality"] / NORM_QUALITY
    tgt_f = batch["firmness"] / NORM_FIRMNESS
    tgt_b = batch["brix"] / NORM_BRIX
    tgt_a = batch["acidity"] / NORM_ACIDITY
    tgt_m = batch["mold"]
    tgt_ci = batch["cold_injury"]
    tgt_e = torch.log1p(torch.clamp(batch["ethylene"], min=0.0, max=500.0))
    tgt_tf = batch["fruit_temp"] / NORM_TEMP_C
    tgt_ml = batch["mold_lag"]

    m_a = batch["has_acidity"].unsqueeze(1)
    m_e = batch["has_ethylene"].unsqueeze(1)
    m_ft = batch["has_fruit_temp"].unsqueeze(1)
    m_ml = batch["has_mold_lag"].unsqueeze(1)

    # 1. Normalized trajectory Huber loss
    loss_q = F.huber_loss(ch_q, tgt_q, delta=0.1)
    loss_traj = (
        2.0 * loss_q
        + 2.0 * F.huber_loss(ch_f, tgt_f, delta=0.1)
        + 2.0 * F.huber_loss(ch_b, tgt_b, delta=0.1)
        + 1.5 * _masked_huber(ch_a, tgt_a, m_a, 0.1)
        + 2.0 * F.huber_loss(ch_m, tgt_m, delta=0.05)
        + 1.0 * F.huber_loss(ch_ci, tgt_ci, delta=0.05)
        + 0.8 * _masked_huber(ch_e, tgt_e, m_e, 0.1)
        + 0.5 * _masked_huber(ch_tf, tgt_tf, m_ft, 0.1)
        + 0.5 * _masked_huber(ch_ml, tgt_ml, m_ml, 0.05)
    )

    # 2. Day-0 anchoring loss
    zeros_b = torch.zeros_like(ch_m[:, 0])
    loss_t0 = (
        F.huber_loss(ch_f[:, 0], tgt_f[:, 0], delta=0.05)
        + F.huber_loss(ch_b[:, 0], tgt_b[:, 0], delta=0.05)
        + _masked_huber(ch_a[:, 0], tgt_a[:, 0], batch["has_acidity"], 0.05)
        + F.huber_loss(ch_m[:, 0], zeros_b, delta=0.02)
        + F.huber_loss(ch_ci[:, 0], zeros_b, delta=0.02)
        + _masked_huber(ch_ml[:, 0], zeros_b, batch["has_mold_lag"], 0.02)
        + _masked_huber(ch_tf[:, 0], tgt_tf[:, 0], batch["has_fruit_temp"], 0.05)
    )

    # 3. Soft monotonicity penalties
    loss_mono = (
        F.relu(ch_f[:, 1:] - ch_f[:, :-1]).mean()
        + (F.relu(ch_a[:, 1:] - ch_a[:, :-1]) * m_a).mean()
        + F.relu(ch_m[:, :-1] - ch_m[:, 1:]).mean()
        + F.relu(ch_ci[:, :-1] - ch_ci[:, 1:]).mean()
        + (F.relu(ch_ml[:, :-1] - ch_ml[:, 1:]) * m_ml).mean()
    )

    # 4. Temporal derivative L1 loss
    loss_deriv = sum(
        F.l1_loss(p[:, 1:] - p[:, :-1], t[:, 1:] - t[:, :-1])
        for p, t in ((ch_q, tgt_q), (ch_f, tgt_f), (ch_b, tgt_b), (ch_m, tgt_m))
    )

    # 5. Auxiliary survival BCE + milestone regression
    t_grid = torch.arange(seq_out.shape[1], device=seq_out.device, dtype=seq_out.dtype).unsqueeze(0)
    target_mkt = (t_grid <= batch["point_a_day"].unsqueeze(1)).to(seq_out.dtype)
    target_alive = (t_grid < batch["point_b_day"].unsqueeze(1)).to(seq_out.dtype)
    loss_surv = (
        F.binary_cross_entropy_with_logits(logits_mkt, target_mkt)
        + F.binary_cross_entropy_with_logits(logits_alive, target_alive)
    )

    tgt_pa = batch["point_a_day"] / NORM_MILESTONE_DAYS
    tgt_pb = batch["point_b_day"] / NORM_MILESTONE_DAYS
    loss_pt = (
        F.huber_loss(milestone_out[:, 0], tgt_pa, delta=0.1)
        + F.huber_loss(milestone_out[:, 1], tgt_pb, delta=0.1)
        + F.relu(milestone_out[:, 0] - milestone_out[:, 1]).mean()
    )

    total = loss_traj + 5.0 * loss_t0 + 2.0 * loss_mono + loss_deriv + loss_surv + 2.0 * loss_pt
    metrics = {
        "total": float(total.detach().cpu()),
        "q": float(loss_q.detach().cpu()),
        "t0": float(loss_t0.detach().cpu()),
        "pt": float(loss_pt.detach().cpu()),
    }
    return total, metrics


def _run_epoch(
    model: LifecycleLSTM,
    loader: _TensorBatchLoader,
    device: torch.device,
    optimizer: Optional[torch.optim.Optimizer] = None,
    use_amp: bool = False,
) -> float:
    training = optimizer is not None
    model.train(training)
    losses = []
    use_foreach = device.type != "xpu"

    with torch.set_grad_enabled(training):
        for batch in loader:
            batch = {k: v.to(device, non_blocking=True) for k, v in batch.items()}
            amp_ctx = (
                torch.amp.autocast(device.type, dtype=torch.bfloat16)
                if use_amp
                else contextlib.nullcontext()
            )
            with amp_ctx:
                preds = model(
                    batch["fruit_id"],
                    batch["stakeholder_id"],
                    batch["mode_id"],
                    batch["static_cont"],
                    batch["dyn_cont"],
                    batch["pkg_id"],
                )
            preds = (preds[0].float(), preds[1].float())
            loss, _ = compute_multitask_loss(preds, batch)
            if not torch.isfinite(loss):
                raise RuntimeError("Non-finite loss encountered.")

            if training:
                optimizer.zero_grad(set_to_none=True)
                loss.backward()
                torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0, foreach=use_foreach)
                optimizer.step()

            losses.append(float(loss.detach().cpu()))

    return float(np.mean(losses))


def train_model(
    train_npz: str | Path,
    val_npz: str | Path,
    catalog_path: str | Path,
    checkpoint_path: str | Path,
    metrics_path: str | Path,
    epochs: int = 10,
    batch_size: int = 32,
    lr: float = 2e-3,
    hidden_size: int = 256,
    latent_dim: int = 128,
    seed: int = 42,
) -> Path:
    """Train LifecycleLSTM and save best validation checkpoint."""
    torch.manual_seed(seed)
    catalog = PublicCatalog.load(catalog_path)
    device = select_device()
    use_amp = device.type in ("cuda", "xpu")
    print(f"[train] Device: {_device_description(device)} | amp_bf16={use_amp} | batch_size={batch_size}")

    train_loader = _TensorBatchLoader(TrajectoryDataset(train_npz), batch_size=batch_size, shuffle=True)
    val_loader = _TensorBatchLoader(TrajectoryDataset(val_npz), batch_size=batch_size, shuffle=False)

    model = LifecycleLSTM(
        num_fruits=catalog.num_fruits,
        hidden_size=hidden_size,
        latent_dim=latent_dim,
    ).to(device)
    optimizer = torch.optim.AdamW(
        model.parameters(),
        lr=lr,
        weight_decay=1e-4,
        foreach=(device.type != "xpu"),
    )
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=max(1, epochs))

    best_val = float("inf")
    ckpt_file = Path(checkpoint_path)
    ckpt_file.parent.mkdir(parents=True, exist_ok=True)
    history = []

    for epoch in range(1, epochs + 1):
        t0 = time.perf_counter()
        tr_mean = _run_epoch(model, train_loader, device, optimizer=optimizer, use_amp=use_amp)
        scheduler.step()
        va_mean = _run_epoch(model, val_loader, device, use_amp=use_amp)
        if device.type == "xpu":
            torch.xpu.synchronize()
        elapsed = time.perf_counter() - t0

        history.append(
            {
                "epoch": epoch,
                "train_loss": tr_mean,
                "val_loss": va_mean,
                "time_s": round(elapsed, 2),
            }
        )
        print(
            f"[train] Epoch {epoch:03d}/{epochs:03d} | train_loss={tr_mean:.5f} "
            f"| val_loss={va_mean:.5f} | time={elapsed:.1f}s"
        )

        if va_mean < best_val:
            best_val = va_mean
            torch.save(
                {
                    "model_state_dict": {k: v.detach().cpu() for k, v in model.state_dict().items()},
                    "num_fruits": catalog.num_fruits,
                    "hidden_size": hidden_size,
                    "latent_dim": latent_dim,
                    "best_val_loss": best_val,
                    "epoch": epoch,
                },
                ckpt_file,
            )

        if device.type == "xpu":
            torch.xpu.empty_cache()

    m_file = Path(metrics_path)
    m_file.parent.mkdir(parents=True, exist_ok=True)
    m_file.write_text(
        json.dumps(
            {"best_val_loss": best_val, "device": str(device), "history": history},
            indent=2,
        ),
        encoding="utf-8",
    )
    return ckpt_file
