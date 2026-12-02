"""CLI orchestrator for dataset generation, LSTM training, ONNX export, evaluation, and audit."""

import argparse
from pathlib import Path
import sys

_REPO_ROOT = str(Path(__file__).resolve().parents[1])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

PRESETS = {
    "quick": dict(n_train=400, n_val=80, horizon_days=180, epochs=10, batch_size=32, workers=4),
    "full": dict(n_train=40000, n_val=8000, horizon_days=365, epochs=20, batch_size=64, workers=8),
}


def main() -> None:
    parser = argparse.ArgumentParser(description="Lifecycle LSTM pipeline.")
    parser.add_argument("command", choices=["generate", "train", "export", "evaluate", "audit", "all"])
    parser.add_argument("--preset", choices=["quick", "full"], default="quick")
    parser.add_argument("--data-dir", default="obfuscation/data")
    parser.add_argument("--artifacts-dir", default="obfuscation/artifacts")
    parser.add_argument("--n-train", type=int, default=None)
    parser.add_argument("--n-val", type=int, default=None)
    parser.add_argument("--horizon-days", type=int, default=None)
    parser.add_argument("--epochs", type=int, default=None)
    parser.add_argument("--batch-size", type=int, default=None)
    parser.add_argument("--workers", type=int, default=None)
    parser.add_argument("--hidden-size", type=int, default=256)
    parser.add_argument("--latent-dim", type=int, default=128)
    parser.add_argument("--lr", type=float, default=2e-3)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    cfg = dict(PRESETS[args.preset])
    for key in cfg:
        override = getattr(args, key)
        if override is not None:
            cfg[key] = override

    data_dir = Path(args.data_dir)
    art_dir = Path(args.artifacts_dir)
    train_npz = data_dir / "train.npz"
    val_npz = data_dir / "val.npz"
    catalog = art_dir / "catalog.json"
    checkpoint = art_dir / "best_model.pt"
    onnx_model = art_dir / "lifecycle_lstm.onnx"

    steps = ("generate", "train", "export", "evaluate") if args.command == "all" else (args.command,)

    if "generate" in steps:
        from obfuscation.teacher.dataset_generator import generate_dataset

        generate_dataset(
            out_dir=data_dir,
            catalog_path=catalog,
            n_train=cfg["n_train"],
            n_val=cfg["n_val"],
            horizon_days=cfg["horizon_days"],
            workers=cfg["workers"],
            seed=args.seed,
        )

    if "train" in steps:
        from obfuscation.teacher.train import train_model

        train_model(
            train_npz=train_npz,
            val_npz=val_npz,
            catalog_path=catalog,
            checkpoint_path=checkpoint,
            metrics_path=art_dir / "train_metrics.json",
            epochs=cfg["epochs"],
            batch_size=cfg["batch_size"],
            lr=args.lr,
            hidden_size=args.hidden_size,
            latent_dim=args.latent_dim,
            seed=args.seed,
        )

    if "export" in steps:
        from obfuscation.teacher.export_onnx import export_to_onnx

        export_to_onnx(
            checkpoint_path=checkpoint,
            catalog_path=catalog,
            onnx_path=onnx_model,
            manifest_path=art_dir / "export_manifest.json",
        )

    if "evaluate" in steps or "audit" in steps:
        from obfuscation.teacher.evaluate import evaluate_all

        evaluate_all(
            onnx_path=onnx_model,
            val_npz=val_npz,
            catalog_path=catalog,
            report_path=art_dir / "eval_report.json",
            csv_out=art_dir / "scenario_comparison.csv",
            audit_only=(args.command == "audit"),
        )


if __name__ == "__main__":
    main()
