"""Extensible wrapper around the private mechanistic ODE engine in LC_model_v0_2_0.py."""

import inspect
from pathlib import Path
import sys
from typing import Any, Callable, Dict, List, Optional, Sequence
import numpy as np

_REPO_ROOT = str(Path(__file__).resolve().parents[2])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

import LC_model_v0_2_0 as lc_model  # noqa: E402
from obfuscation.common.catalog import FruitEntry, PublicCatalog, STAKEHOLDERS  # noqa: E402

MAX_ETHYLENE_PPM = 500.0

# Register simulation entrypoints from LC_model_v0_2_0 here when adding new engine modes.
ENGINE_REGISTRY: Dict[str, Callable[..., Any]] = {
    "no_ethylene": lc_model.run_simulation_sofia_machado,
    "with_ethylene": lc_model.run_simulation_prof_luis_paulo,
}


def _call_engine(engine_fn: Callable[..., Any], candidate_kwargs: Dict[str, Any]) -> Any:
    """Invoke an LC_model engine forwarding only the parameters its signature accepts."""
    sig = inspect.signature(engine_fn)
    accepts_varkw = any(
        param.kind == inspect.Parameter.VAR_KEYWORD for param in sig.parameters.values()
    )
    if accepts_varkw:
        filtered = candidate_kwargs
    else:
        filtered = {k: v for k, v in candidate_kwargs.items() if k in sig.parameters}
    return engine_fn(**filtered)


def build_public_catalog_from_teacher() -> PublicCatalog:
    """Extract strictly non-sensitive UI metadata into a PublicCatalog."""
    entries: List[FruitEntry] = []
    for idx, (key, preset) in enumerate(lc_model.PRESETS.items()):
        entries.append(
            FruitEntry(
                id=idx,
                key=key,
                label=str(preset.get("label", key)),
                default_firmness=float(preset.get("firmness_0_default", 50.0)),
                default_brix=float(preset.get("brix_0_default", 12.0)),
                default_acidity=float(preset.get("acidity_0_default", 0.5)),
                default_caliber_mm=float(preset.get("calibre_ref_mm", 65.0)),
            )
        )
    return PublicCatalog(fruits=entries, stakeholders=STAKEHOLDERS)


def _pad_series(
    seq: Optional[Sequence[Any]],
    seq_len: int,
    default: Any,
    cast: Callable[[Any], Any],
) -> List[Any]:
    """Truncate or extend a sequence to seq_len by repeating its final element."""
    if seq is None or len(seq) == 0:
        return [default] * seq_len
    out = [cast(x) for x in seq[:seq_len]]
    if len(out) < seq_len:
        out.extend([out[-1]] * (seq_len - len(out)))
    return out


def _sample_daily_array(
    arr: Optional[Sequence[float]],
    sample_indices: np.ndarray,
    seq_len: int,
    fallback_value: float = 0.0,
    min_value: Optional[float] = None,
    max_value: Optional[float] = None,
) -> np.ndarray:
    """Sample a dt=0.05 ODE array at daily indices, sanitizing overflows and padding short tails."""
    if arr is None or len(arr) == 0:
        return np.full(seq_len, fallback_value, dtype=np.float32)

    src = np.nan_to_num(
        np.asarray(arr, dtype=np.float64),
        nan=fallback_value,
        posinf=max_value if max_value is not None else fallback_value,
        neginf=min_value if min_value is not None else fallback_value,
    )
    if min_value is not None or max_value is not None:
        src = np.clip(src, min_value, max_value)

    if len(src) <= int(sample_indices[-1]):
        pad_len = int(sample_indices[-1]) + 1 - len(src)
        src = np.concatenate([src, np.full(pad_len, src[-1], dtype=np.float64)])
    return src[sample_indices].astype(np.float32)


def simulate_daily_trajectory(
    fruit_key: str,
    stakeholder: str,
    use_ethylene_mode: bool,
    T_c: Sequence[float],
    RH_pct: Sequence[float],
    E_ext_ppm: Optional[Sequence[float]] = None,
    packaging_methods: Optional[Sequence[str]] = None,
    firmness_0: Optional[float] = None,
    brix_0: Optional[float] = None,
    acidity_0: Optional[float] = None,
    caliber_mm: Optional[float] = None,
    handling_damage: float = 0.0,
    horizon_days: int = 180,
    dt: float = 0.05,
    engine_mode: Optional[str] = None,
    **extra_kwargs: Any,
) -> Dict[str, Any]:
    """Run the private ODE Teacher and sample daily ground-truth trajectories [0..horizon_days]."""
    preset = lc_model.PRESETS[fruit_key]
    f0 = float(preset["firmness_0_default"] if firmness_0 is None else firmness_0)
    b0 = float(preset["brix_0_default"] if brix_0 is None else brix_0)
    a0 = float(preset.get("acidity_0_default", 0.5) if acidity_0 is None else acidity_0)

    seq_len = int(horizon_days) + 1
    T_list = _pad_series(T_c, seq_len, 4.0, float)
    RH_list = _pad_series(RH_pct, seq_len, 90.0, float)
    E_list = _pad_series(E_ext_ppm, seq_len, 0.0, lambda x: max(0.0, float(x)))
    pkg_list = _pad_series(packaging_methods, seq_len, "bulk", str)

    mode_key = engine_mode or ("with_ethylene" if use_ethylene_mode else "no_ethylene")
    if mode_key not in ENGINE_REGISTRY:
        raise KeyError(f"Unknown engine_mode '{mode_key}'. Available: {list(ENGINE_REGISTRY)}")

    candidate_kwargs: Dict[str, Any] = {
        "fruit_key": fruit_key,
        "T_c": T_list,
        "RH_pct": RH_list,
        "E_ext_ppm": E_list,
        "days": len(T_list),
        "firmness_0_user": f0,
        "brix_0_user": b0,
        "acidity_0_user": a0,
        "packaging_methods": pkg_list,
        "current_owner_type": stakeholder,
        "caliber_mm": caliber_mm,
        "handling_damage": float(handling_damage),
        "dt": dt,
        **extra_kwargs,
    }
    with np.errstate(over="ignore", invalid="ignore"):
        _, _, _, _, _, pt_a, pt_b, arrays = _call_engine(ENGINE_REGISTRY[mode_key], candidate_kwargs)

    idx = np.round(np.arange(seq_len) / dt).astype(int)
    has_ft = bool(arrays.get("fruit_temperature") is not None and len(arrays["fruit_temperature"]) > 0)
    has_acidity = bool(arrays.get("acidity") is not None and len(arrays["acidity"]) > 0)
    has_ethylene = bool(arrays.get("ethylene") is not None and len(arrays["ethylene"]) > 0)
    has_mold_lag = bool(arrays.get("mold_lag_progress") is not None and len(arrays["mold_lag_progress"]) > 0)

    if has_ft:
        fruit_temp = _sample_daily_array(arrays.get("fruit_temperature"), idx, seq_len, 0.0, -50.0, 100.0)
    else:
        fruit_temp = np.asarray(T_list, dtype=np.float32)

    return {
        "T_c": np.asarray(T_list, dtype=np.float32),
        "RH_pct": np.asarray(RH_list, dtype=np.float32),
        "E_ext_ppm": np.asarray(E_list, dtype=np.float32),
        "packaging_methods": pkg_list,
        "firmness_0": f0,
        "brix_0": b0,
        "acidity_0": a0,
        "caliber_mm": caliber_mm,
        "handling_damage": float(handling_damage),
        "quality": _sample_daily_array(arrays.get("quality"), idx, seq_len, 0.0, 0.0, 100.0),
        "firmness": _sample_daily_array(arrays.get("firmness"), idx, seq_len, f0, 0.0, 1000.0),
        "brix": _sample_daily_array(arrays.get("brix"), idx, seq_len, b0, 0.0, 1000.0),
        "acidity": _sample_daily_array(arrays.get("acidity"), idx, seq_len, a0, 0.0, 1000.0),
        "mold": _sample_daily_array(arrays.get("mold"), idx, seq_len, 0.0, 0.0, 1.0),
        "cold_injury": _sample_daily_array(arrays.get("cold_injury"), idx, seq_len, 0.0, 0.0, 1.0),
        "ethylene": _sample_daily_array(arrays.get("ethylene"), idx, seq_len, 0.0, 0.0, MAX_ETHYLENE_PPM),
        "fruit_temp": fruit_temp,
        "mold_lag": _sample_daily_array(arrays.get("mold_lag_progress"), idx, seq_len, 0.0, 0.0, 1.0),
        "point_a_day": float(pt_a) if np.isfinite(pt_a) else 0.0,
        "point_b_day": float(pt_b) if np.isfinite(pt_b) else 0.0,
        "has_acidity": float(has_acidity),
        "has_ethylene": float(has_ethylene),
        "has_fruit_temp": float(has_ft),
        "has_mold_lag": float(has_mold_lag),
    }
