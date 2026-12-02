"""Domain-randomized synthetic dataset generator using the private ODE Teacher."""

from multiprocessing import Pool
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import numpy as np

from obfuscation.common.catalog import PACKAGING_TYPES, STAKEHOLDERS, build_model_inputs
from obfuscation.teacher.ode_teacher import (
    build_public_catalog_from_teacher,
    lc_model,
    simulate_daily_trajectory,
)

# Operational temperature bands covering standard cold chain and ambient storage
TEMP_BANDS = {
    "cold": (-0.5, 4.0),
    "chilling": (2.0, 7.5),
    "retail": (8.0, 18.0),
    "ambient": (18.0, 28.0),
}
OUTLIER_FRACTION = 0.25
_CATALOG = None


def _get_catalog():
    global _CATALOG
    if _CATALOG is None:
        _CATALOG = build_public_catalog_from_teacher()
    return _CATALOG


def _sample_ethylene(rng: np.random.Generator, is_outlier: bool) -> float:
    """Sample exogenous ethylene (ppm) using log-uniform operational or wide outlier bounds."""
    if is_outlier:
        if rng.random() < 0.5:
            return float(rng.uniform(0.0, 20.0))
        return float(np.exp(rng.uniform(np.log(0.01), np.log(20.0))))
    return float(np.exp(rng.uniform(np.log(0.01), np.log(5.0))))


def _fill_segments(
    rng: np.random.Generator,
    T_seq: np.ndarray,
    RH_seq: np.ndarray,
    E_seq: np.ndarray,
    pkg_seq: List[str],
    end_day: int,
    n_segments: int,
    use_ethylene_mode: bool,
    is_outlier: bool,
) -> None:
    """Populate [0, end_day) with piecewise-constant cold-chain segments."""
    if end_day <= 1 or n_segments <= 1:
        cuts: List[int] = []
    else:
        interior_days = np.arange(1, end_day)
        n_cuts = min(n_segments - 1, len(interior_days))
        cuts = sorted(rng.choice(interior_days, size=n_cuts, replace=False).tolist()) if n_cuts > 0 else []

    bounds = [0] + cuts + [end_day]
    eth_prob = 0.75 if is_outlier else 0.70

    for seg_idx, (start, end) in enumerate(zip(bounds[:-1], bounds[1:])):
        if is_outlier:
            t_val = float(rng.uniform(-20.0, 45.0))
            rh_val = float(rng.uniform(0.0, 100.0))
        else:
            t_hi = 12.0 if seg_idx == 0 else 28.0
            t_val = float(rng.uniform(-0.5, t_hi))
            rh_val = float(rng.uniform(40.0, 100.0))

        eth_val = _sample_ethylene(rng, is_outlier) if (use_ethylene_mode and rng.random() < eth_prob) else 0.0
        pkg_val = str(rng.choice(PACKAGING_TYPES))

        T_seq[start:end] = t_val
        RH_seq[start:end] = rh_val
        E_seq[start:end] = eth_val
        pkg_seq[start:end] = [pkg_val] * (end - start)


def _sample_environment(
    rng: np.random.Generator,
    seq_len: int,
    use_ethylene_mode: bool,
    is_outlier: bool,
) -> Tuple[List[float], List[float], List[float], List[str]]:
    """Sample 3-regime environment: 25% constant, 45% H+constant tail, 30% full multi-segment."""
    T_seq = np.zeros(seq_len, dtype=np.float32)
    RH_seq = np.zeros(seq_len, dtype=np.float32)
    E_seq = np.zeros(seq_len, dtype=np.float32)
    pkg_seq: List[str] = ["bulk"] * seq_len

    regime = rng.random()
    if regime < 0.25:
        # Regime 1 (25%): Constant storage (operational band or wide outlier stress)
        if is_outlier:
            T_seq[:] = float(rng.uniform(-20.0, 45.0))
            RH_seq[:] = float(rng.uniform(0.0, 100.0))
        else:
            band = str(rng.choice(list(TEMP_BANDS)))
            lo, hi = TEMP_BANDS[band]
            T_seq[:] = float(rng.uniform(lo, hi))
            RH_seq[:] = float(rng.uniform(40.0, 100.0))

        E_seq[:] = _sample_ethylene(rng, is_outlier) if use_ethylene_mode else 0.0
        pkg_seq = [str(rng.choice(PACKAGING_TYPES))] * seq_len
    elif regime < 0.70:
        # Regime 2 (45%): Inference-matched variable history H [1, 180] + constant projection tail
        max_h = min(180, max(1, seq_len - 1))
        history_days = int(rng.integers(1, max_h + 1))
        n_segments = int(rng.integers(1, min(6, history_days + 1) + 1)) if history_days > 1 else 1
        _fill_segments(
            rng, T_seq, RH_seq, E_seq, pkg_seq, history_days, n_segments, use_ethylene_mode, is_outlier
        )
        T_seq[history_days:] = T_seq[history_days - 1]
        RH_seq[history_days:] = RH_seq[history_days - 1]
        E_seq[history_days:] = E_seq[history_days - 1]
        pkg_seq[history_days:] = [pkg_seq[history_days - 1]] * (seq_len - history_days)
    else:
        # Regime 3 (30%): Full-horizon multi-segment cold chain (2-8 segments)
        n_segments = int(rng.integers(2, 9))
        _fill_segments(
            rng, T_seq, RH_seq, E_seq, pkg_seq, seq_len, n_segments, use_ethylene_mode, is_outlier
        )

    if use_ethylene_mode and np.all(E_seq <= 0.0):
        E_seq[: max(1, seq_len // 4)] = _sample_ethylene(rng, is_outlier)

    if rng.random() < 0.5:
        t_std = 1.0 if is_outlier else 0.4
        rh_std = 3.0 if is_outlier else 1.5
        T_seq = np.clip(T_seq + rng.normal(0.0, t_std, size=seq_len), -25.0, 50.0)
        RH_seq = np.clip(RH_seq + rng.normal(0.0, rh_std, size=seq_len), 0.0, 100.0)

    return T_seq.tolist(), RH_seq.tolist(), E_seq.tolist(), pkg_seq


def _generate_single_sample(args: Tuple[int, int, int, int, int, int]) -> Dict[str, Any]:
    """Worker function to simulate and pack a single training/validation sample."""
    sample_idx, fruit_id, stakeholder_id, mode_id, horizon_days, seed = args
    rng = np.random.default_rng(seed + sample_idx * 9973)
    fruit_key = _get_catalog().fruits[fruit_id].key
    preset = lc_model.PRESETS[fruit_key]
    is_outlier = bool(rng.random() < OUTLIER_FRACTION)

    if is_outlier:
        f0 = float(rng.uniform(0.0, 150.0))
        b0 = float(rng.uniform(0.0, 40.0))
        a0 = float(rng.uniform(0.0, 10.0))
    else:
        f_min = float(preset["firmness_min"])
        b_min = float(preset["brix_min"])
        b_max = float(preset["brix_max"])
        a_min = float(preset.get("acidity_min", 0.15))

        f0 = max(f_min + 2.0, float(preset["firmness_0_default"]) * float(rng.uniform(0.65, 1.35)))
        b0 = float(
            np.clip(
                float(preset["brix_0_default"]) * float(rng.uniform(0.75, 1.25)),
                b_min + 0.2,
                b_max - 0.2,
            )
        )
        a0 = max(a_min + 0.05, float(preset.get("acidity_0_default", 0.5)) * float(rng.uniform(0.65, 1.35)))

    caliber_mm: Optional[float] = None
    if rng.random() < 0.5:
        ref_cal = float(preset.get("calibre_ref_mm", 65.0))
        caliber_mm = float(np.clip(ref_cal * rng.uniform(0.45, 2.2), 10.0, 200.0))

    handling_damage = 0.0 if rng.random() < 0.5 else float(rng.uniform(0.05, 1.0))

    use_ethylene_mode = bool(mode_id == 1)
    T_c, RH_pct, E_ext, pkg_methods = _sample_environment(
        rng, horizon_days + 1, use_ethylene_mode, is_outlier
    )
    sim = simulate_daily_trajectory(
        fruit_key=fruit_key,
        stakeholder=STAKEHOLDERS[stakeholder_id],
        use_ethylene_mode=use_ethylene_mode,
        T_c=T_c,
        RH_pct=RH_pct,
        E_ext_ppm=E_ext,
        packaging_methods=pkg_methods,
        firmness_0=f0,
        brix_0=b0,
        acidity_0=a0,
        caliber_mm=caliber_mm,
        handling_damage=handling_damage,
        horizon_days=horizon_days,
        dt=0.05,
    )
    inputs = build_model_inputs(
        fruit_id=fruit_id,
        stakeholder_id=stakeholder_id,
        mode_id=mode_id,
        firmness_0=f0,
        brix_0=b0,
        acidity_0=a0,
        T_c=sim["T_c"],
        RH_pct=sim["RH_pct"],
        E_ext_ppm=sim["E_ext_ppm"],
        packaging_methods=sim["packaging_methods"],
        caliber_mm=caliber_mm,
        handling_damage=handling_damage,
        dt_days=1.0,
    )

    sample: Dict[str, Any] = {}
    for k in ("fruit_id", "stakeholder_id", "mode_id", "static_cont", "dyn_cont", "pkg_id"):
        sample[k] = inputs[k][0]
    for k in ("quality", "firmness", "brix", "acidity", "mold", "cold_injury", "ethylene", "fruit_temp", "mold_lag"):
        sample[k] = sim[k]
    for k in ("point_a_day", "point_b_day", "has_acidity", "has_ethylene", "has_fruit_temp", "has_mold_lag"):
        sample[k] = np.float32(sim[k])
    return sample


def _build_balanced_tasks(
    n_samples: int,
    num_fruits: int,
    horizon_days: int,
    seed: int,
) -> List[Tuple[int, int, int, int, int, int]]:
    rng = np.random.default_rng(seed)
    combos = [
        (f_id, s_id, m_id)
        for f_id in range(num_fruits)
        for s_id in range(len(STAKEHOLDERS))
        for m_id in (0, 1)
    ]
    tasks: List[Tuple[int, int, int, int, int, int]] = []
    for i in range(n_samples):
        if i < len(combos):
            f_id, s_id, m_id = combos[i]
        else:
            f_id = int(rng.integers(0, num_fruits))
            s_id = int(rng.integers(0, len(STAKEHOLDERS)))
            m_id = int(rng.integers(0, 2))
        tasks.append((i, f_id, s_id, m_id, horizon_days, seed))
    return tasks


def _collate_samples(samples: List[Dict[str, Any]]) -> Dict[str, np.ndarray]:
    collated = {k: np.stack([s[k] for s in samples], axis=0) for k in samples[0]}
    for k, arr in collated.items():
        if np.issubdtype(arr.dtype, np.floating) and not np.all(np.isfinite(arr)):
            raise ValueError(f"Non-finite values detected in generated array '{k}'.")
    return collated


def generate_dataset(
    out_dir: str | Path,
    catalog_path: str | Path,
    n_train: int = 400,
    n_val: int = 80,
    horizon_days: int = 180,
    workers: int = 4,
    seed: int = 42,
) -> Tuple[Path, Path, Path]:
    """Generate train.npz, val.npz, and public catalog.json."""
    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    catalog = build_public_catalog_from_teacher()
    cat_file = catalog.save(catalog_path)

    train_tasks = _build_balanced_tasks(n_train, catalog.num_fruits, horizon_days, seed)
    val_tasks = _build_balanced_tasks(n_val, catalog.num_fruits, horizon_days, seed + 100_000)

    if workers > 1:
        with Pool(processes=workers) as pool:
            train_samples = pool.map(_generate_single_sample, train_tasks)
            val_samples = pool.map(_generate_single_sample, val_tasks)
    else:
        train_samples = [_generate_single_sample(t) for t in train_tasks]
        val_samples = [_generate_single_sample(t) for t in val_tasks]

    train_file = out_path / "train.npz"
    val_file = out_path / "val.npz"
    np.savez_compressed(train_file, **_collate_samples(train_samples))
    np.savez_compressed(val_file, **_collate_samples(val_samples))

    print(
        f"[dataset_generator] Saved train={train_file} ({n_train}x{horizon_days + 1}), "
        f"val={val_file} ({n_val}x{horizon_days + 1}), catalog={cat_file}"
    )
    return train_file, val_file, cat_file
