"""Zero-leakage public catalog, ID resolvers, and global affine feature normalizers."""

from dataclasses import asdict, dataclass
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence
import numpy as np

FEATURE_SCHEMA_VERSION = "1.0"
STAKEHOLDERS: List[str] = ["Producer", "Processor", "Retailer", "Industry"]
PACKAGING_TYPES: List[str] = ["bulk", "open_box", "perforated_bag", "map_sealed"]
ENGINE_MODES: Dict[str, int] = {"no_ethylene": 0, "with_ethylene": 1}

# Global affine scaling constants (strictly fruit-agnostic)
NORM_QUALITY = 100.0
NORM_FIRMNESS = 100.0
NORM_BRIX = 30.0
NORM_ACIDITY = 3.0
NORM_CALIBER_MM = 100.0
NORM_TEMP_C = 25.0
NORM_DT_C = 15.0
NORM_RH_PCT = 100.0
NORM_DRH_PCT = 50.0
NORM_LOG_T = 6.0
NORM_MILESTONE_DAYS = 100.0

ONNX_INPUT_NAMES = ["fruit_id", "stakeholder_id", "mode_id", "static_cont", "dyn_cont", "pkg_id"]
ONNX_OUTPUT_NAMES = ["seq_out", "milestone_out"]


@dataclass(frozen=True)
class FruitEntry:
    id: int
    key: str
    label: str
    default_firmness: float
    default_brix: float
    default_acidity: float
    default_caliber_mm: float = 65.0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class PublicCatalog:
    """Public UI/API metadata catalog containing zero kinetic constants or thresholds."""

    def __init__(
        self,
        fruits: Sequence[FruitEntry],
        stakeholders: Optional[Sequence[str]] = None,
        packaging_types: Optional[Sequence[str]] = None,
        version: str = "1.0",
        feature_schema_version: str = FEATURE_SCHEMA_VERSION,
    ) -> None:
        self.fruits: List[FruitEntry] = list(fruits)
        self.stakeholders: List[str] = list(stakeholders or STAKEHOLDERS)
        self.packaging_types: List[str] = list(packaging_types or PACKAGING_TYPES)
        self.version = version
        self.feature_schema_version = feature_schema_version
        self._by_key: Dict[str, FruitEntry] = {f.key: f for f in self.fruits}

    @property
    def num_fruits(self) -> int:
        return len(self.fruits)

    @property
    def fruit_keys(self) -> List[str]:
        return [f.key for f in self.fruits]

    def get_fruit(self, key: str) -> FruitEntry:
        return self._by_key[key]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "version": self.version,
            "feature_schema_version": self.feature_schema_version,
            "stakeholders": self.stakeholders,
            "packaging_types": self.packaging_types,
            "fruits": [f.to_dict() for f in self.fruits],
        }

    def save(self, path: str | Path) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(self.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
        return p

    @classmethod
    def load(cls, path: str | Path) -> "PublicCatalog":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(
            fruits=[FruitEntry(**item) for item in data["fruits"]],
            stakeholders=data.get("stakeholders", STAKEHOLDERS),
            packaging_types=data.get("packaging_types", PACKAGING_TYPES),
            version=data.get("version", "1.0"),
            feature_schema_version=data.get("feature_schema_version", FEATURE_SCHEMA_VERSION),
        )


def resolve_fruit_key(catalog: PublicCatalog, fruit_type: str, culture_name: str) -> str:
    """Resolve user fruit_type/culture_name to a canonical catalog fruit key."""
    ft, cn = (fruit_type or "").strip().lower(), (culture_name or "").strip().lower()
    raw = f"{ft}_{cn}" if ft and cn else (ft or cn)
    keys = set(catalog.fruit_keys)
    for candidate in (raw, ft, cn):
        if candidate in keys:
            return candidate
    for k in catalog.fruit_keys:
        if any(q and (q in k or k in q) for q in (ft, cn)):
            return k
    return "kiwi_hayward" if "kiwi_hayward" in keys else catalog.fruit_keys[0]


def resolve_stakeholder_id(owner_type: Optional[str]) -> int:
    """Map an owner/stakeholder string to its canonical ID in STAKEHOLDERS."""
    default_id = STAKEHOLDERS.index("Retailer")
    if not owner_type:
        return default_id
    low = owner_type.lower()
    for idx, name in enumerate(STAKEHOLDERS):
        if name.lower() in low or low in name.lower():
            return idx
    return default_id


def resolve_packaging_id(pkg: Optional[str]) -> int:
    """Map a packaging method string to its canonical ID in PACKAGING_TYPES."""
    low = str(pkg or "").strip().lower()
    return PACKAGING_TYPES.index(low) if low in PACKAGING_TYPES else 0


def build_model_inputs(
    fruit_id: int,
    stakeholder_id: int,
    mode_id: int,
    firmness_0: float,
    brix_0: float,
    acidity_0: float,
    T_c: Sequence[float],
    RH_pct: Sequence[float],
    E_ext_ppm: Optional[Sequence[float]] = None,
    packaging_methods: Optional[Sequence[Optional[str]]] = None,
    caliber_mm: Optional[float] = None,
    handling_damage: float = 0.0,
    dt_days: float = 1.0,
) -> Dict[str, np.ndarray]:
    """Build unbatched [1, ...] NumPy inputs shared identically by training, ONNX, and runtime."""
    seq_len = len(T_c)
    if seq_len == 0 or len(RH_pct) != seq_len:
        raise ValueError("T_c and RH_pct must be non-empty and of equal length.")

    T_arr = np.asarray(T_c, dtype=np.float32)
    RH_arr = np.asarray(RH_pct, dtype=np.float32)
    E_arr = (
        np.zeros(seq_len, dtype=np.float32)
        if E_ext_ppm is None
        else np.asarray([0.0 if e is None else max(0.0, float(e)) for e in E_ext_ppm], dtype=np.float32)
    )
    pkg_arr = (
        np.zeros(seq_len, dtype=np.int64)
        if packaging_methods is None
        else np.asarray([resolve_packaging_id(p) for p in packaging_methods], dtype=np.int64)
    )

    cal_flag = 1.0 if (caliber_mm is not None and float(caliber_mm) > 0.0) else 0.0
    cal_norm = (float(caliber_mm) / NORM_CALIBER_MM) if cal_flag else 0.0
    damage = float(np.clip(handling_damage or 0.0, 0.0, 1.0))

    static_cont = np.asarray(
        [
            float(firmness_0) / NORM_FIRMNESS,
            float(brix_0) / NORM_BRIX,
            float(acidity_0) / NORM_ACIDITY,
            cal_norm,
            cal_flag,
            damage,
        ],
        dtype=np.float32,
    )

    dT = np.zeros(seq_len, dtype=np.float32)
    dRH = np.zeros(seq_len, dtype=np.float32)
    if seq_len > 1:
        dT[1:] = T_arr[1:] - T_arr[:-1]
        dRH[1:] = RH_arr[1:] - RH_arr[:-1]

    t_days = np.arange(seq_len, dtype=np.float32) * float(dt_days)
    dyn_cont = np.stack(
        [
            T_arr / NORM_TEMP_C,
            dT / NORM_DT_C,
            RH_arr / NORM_RH_PCT,
            dRH / NORM_DRH_PCT,
            np.log1p(np.maximum(0.0, E_arr)),
            (E_arr > 0.0).astype(np.float32),
            np.full(seq_len, float(dt_days), dtype=np.float32),
            np.log1p(t_days) / NORM_LOG_T,
        ],
        axis=-1,
    ).astype(np.float32)

    return {
        "fruit_id": np.asarray([int(fruit_id)], dtype=np.int64),
        "stakeholder_id": np.asarray([int(stakeholder_id)], dtype=np.int64),
        "mode_id": np.asarray([int(mode_id)], dtype=np.int64),
        "static_cont": static_cont[None, :],
        "dyn_cont": dyn_cont[None, :, :],
        "pkg_id": pkg_arr[None, :],
    }


def decode_model_outputs(seq_out: np.ndarray, milestone_out: np.ndarray) -> Dict[str, np.ndarray]:
    """Unscale raw ONNX outputs into physical display units using generic global factors."""
    seq = np.asarray(seq_out, dtype=np.float64)
    ms = np.asarray(milestone_out, dtype=np.float64)
    point_a = np.maximum(0.0, ms[..., 0] * NORM_MILESTONE_DAYS)
    point_b = np.maximum(point_a, ms[..., 1] * NORM_MILESTONE_DAYS)
    return {
        "quality": np.clip(seq[..., 0] * NORM_QUALITY, 0.0, 100.0),
        "firmness": np.maximum(0.0, seq[..., 1] * NORM_FIRMNESS),
        "brix": np.maximum(0.0, seq[..., 2] * NORM_BRIX),
        "acidity": np.maximum(0.0, seq[..., 3] * NORM_ACIDITY),
        "mold": np.clip(seq[..., 4], 0.0, 1.0),
        "cold_injury": np.clip(seq[..., 5], 0.0, 1.0),
        "ethylene": np.expm1(np.clip(seq[..., 6], 0.0, 6.22)),
        "fruit_temp": seq[..., 7] * NORM_TEMP_C,
        "mold_lag": np.clip(seq[..., 8], 0.0, 1.0),
        "point_a": point_a,
        "point_b": point_b,
    }
