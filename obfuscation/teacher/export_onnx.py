"""Export trained PyTorch FiLM-LSTM model to ONNX (opset 17) with parity verification."""

import inspect
import json
from pathlib import Path
from typing import Dict
import numpy as np
import onnx
import onnxruntime as ort
import torch

from obfuscation.common.catalog import (
    ONNX_INPUT_NAMES,
    ONNX_OUTPUT_NAMES,
    PublicCatalog,
    build_model_inputs,
)
from obfuscation.model.lstm_model import LifecycleLSTM


def export_to_onnx(
    checkpoint_path: str | Path,
    catalog_path: str | Path,
    onnx_path: str | Path,
    manifest_path: str | Path = "obfuscation/artifacts/export_manifest.json",
) -> Dict[str, object]:
    """Export PyTorch checkpoint to ONNX and verify numerical parity at T=30 & T=200."""
    ckpt = torch.load(checkpoint_path, map_location="cpu", weights_only=True)
    catalog = PublicCatalog.load(catalog_path)
    num_fruits = int(ckpt.get("num_fruits", catalog.num_fruits))
    hidden_size = int(ckpt.get("hidden_size", 256))
    latent_dim = int(ckpt.get("latent_dim", 128))

    model = LifecycleLSTM(
        num_fruits=num_fruits,
        hidden_size=hidden_size,
        latent_dim=latent_dim,
    )
    model.load_state_dict(ckpt["model_state_dict"])
    model.eval()

    dummy_np = build_model_inputs(
        fruit_id=0,
        stakeholder_id=2,
        mode_id=0,
        firmness_0=50.0,
        brix_0=13.0,
        acidity_0=0.5,
        T_c=[4.0] * 40,
        RH_pct=[90.0] * 40,
        E_ext_ppm=[0.0] * 40,
        packaging_methods=["bulk"] * 40,
        caliber_mm=70.0,
        handling_damage=0.0,
    )
    dummy_tensors = tuple(torch.from_numpy(dummy_np[k]) for k in ONNX_INPUT_NAMES)

    dynamic_axes = {
        "fruit_id": {0: "batch"},
        "stakeholder_id": {0: "batch"},
        "mode_id": {0: "batch"},
        "static_cont": {0: "batch"},
        "dyn_cont": {0: "batch", 1: "seq_len"},
        "pkg_id": {0: "batch", 1: "seq_len"},
        "seq_out": {0: "batch", 1: "seq_len"},
        "milestone_out": {0: "batch"},
    }
    export_kwargs = {
        "export_params": True,
        "opset_version": 17,
        "do_constant_folding": True,
        "input_names": ONNX_INPUT_NAMES,
        "output_names": ONNX_OUTPUT_NAMES,
        "dynamic_axes": dynamic_axes,
    }
    if "dynamo" in inspect.signature(torch.onnx.export).parameters:
        export_kwargs["dynamo"] = False

    out_onnx = Path(onnx_path)
    out_onnx.parent.mkdir(parents=True, exist_ok=True)
    torch.onnx.export(model, dummy_tensors, str(out_onnx), **export_kwargs)
    onnx.checker.check_model(onnx.load(str(out_onnx)))

    sess = ort.InferenceSession(str(out_onnx), providers=["CPUExecutionProvider"])
    max_diff = 0.0
    for seq_len in (30, 200):
        test_np = build_model_inputs(
            fruit_id=min(1, num_fruits - 1),
            stakeholder_id=1,
            mode_id=1,
            firmness_0=45.0,
            brix_0=12.5,
            acidity_0=0.8,
            T_c=[2.0 if i < seq_len // 2 else 20.0 for i in range(seq_len)],
            RH_pct=[92.0 if i < seq_len // 2 else 75.0 for i in range(seq_len)],
            E_ext_ppm=[0.5] * seq_len,
            packaging_methods=["open_box"] * seq_len,
            caliber_mm=60.0,
            handling_damage=0.2,
        )
        with torch.no_grad():
            pt_outs = model(*tuple(torch.from_numpy(test_np[k]) for k in ONNX_INPUT_NAMES))
        ort_outs = sess.run(ONNX_OUTPUT_NAMES, {k: test_np[k] for k in ONNX_INPUT_NAMES})
        for pt_o, ort_o in zip(pt_outs, ort_outs):
            diff = float(np.max(np.abs(pt_o.numpy() - ort_o)))
            max_diff = max(max_diff, diff)

    if max_diff >= 1e-3:
        raise RuntimeError(f"ONNX parity check failed: max_abs_diff={max_diff:.6f} >= 1e-3")

    manifest: Dict[str, object] = {
        "onnx_path": str(out_onnx),
        "catalog_path": str(catalog_path),
        "opset_version": 17,
        "hidden_size": hidden_size,
        "latent_dim": latent_dim,
        "max_abs_diff": max_diff,
    }
    m_file = Path(manifest_path)
    m_file.parent.mkdir(parents=True, exist_ok=True)
    m_file.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"[export_onnx] Exported {out_onnx} | parity max_abs_diff={max_diff:.2e}")
    return manifest
