"""Standalone regional meteorology and warehouse climate imputation (IPMA profiles)."""

from datetime import datetime, timedelta
import math
from typing import List, Optional, Sequence, Tuple

REGION_PROFILES = {
    "PT-NL": (14.5, 5.0, 83.0, 5.0),
    "PT-NI": (13.5, 10.0, 72.0, 12.0),
    "PT-CL": (15.5, 6.0, 78.0, 6.0),
    "PT-CI": (14.0, 9.0, 70.0, 10.0),
    "PT-LVT": (17.0, 7.0, 72.0, 8.0),
    "PT-AL": (17.5, 11.0, 64.0, 15.0),
    "PT-ALG": (18.5, 6.5, 67.0, 8.0),
    "PT-SM": (8.5, 9.5, 78.0, 12.0),
    "PT-MAD": (19.5, 3.5, 74.0, 4.0),
    "PT-ACO": (17.5, 3.0, 85.0, 4.0),
}


def get_region_weather(region_code: str, target_date: datetime) -> Tuple[float, float]:
    """Return estimated seasonal exterior (temp_c, rh_pct) for a Portuguese IPMA region."""
    base_t, amp_t, base_rh, amp_rh = REGION_PROFILES.get(region_code, (16.0, 7.0, 75.0, 8.0))
    day_of_year = target_date.timetuple().tm_yday
    seasonal = math.sin(2.0 * math.pi * (day_of_year - 110) / 365.0)
    temp = round(base_t + amp_t * seasonal, 1)
    hum = round(base_rh - amp_rh * seasonal, 1)
    return temp, max(10.0, min(100.0, hum))


def _sat_vp_coeff(T_cels: float) -> float:
    return 2.16679 * 6.112 * math.exp((17.67 * T_cels) / (T_cels + 243.5))


def calc_absolute_humidity(T_cels: float, RH_pct: float) -> float:
    """Compute absolute humidity (g/m^3) from Celsius temperature and relative humidity."""
    return (RH_pct * _sat_vp_coeff(T_cels)) / (T_cels + 273.15)


def calc_relative_humidity(T_cels: float, HA: float) -> float:
    """Compute relative humidity (%) capped at 100% from temperature and absolute humidity."""
    hr = (HA * (T_cels + 273.15)) / _sat_vp_coeff(T_cels)
    return min(hr, 100.0)


def simulate_warehouse_climate(
    T_ext_series: Sequence[float],
    HR_ext_series: Sequence[float],
    alphas: Optional[Sequence[float]] = None,
    T_int_initial: Optional[float] = None,
) -> Tuple[List[float], List[float]]:
    """Simulate indoor warehouse temperature & humidity via first-order thermal smoothing."""
    n = len(T_ext_series)
    if not n or n != len(HR_ext_series):
        return [], []

    if alphas is None:
        alpha_list = [0.9] * n
    elif isinstance(alphas, Sequence):
        alpha_list = list(alphas)
    else:
        alpha_list = [float(alphas)] * n

    T_int_series: List[float] = []
    HR_int_series: List[float] = []
    T_prev = T_ext_series[0] if T_int_initial is None else T_int_initial

    for T_ext, HR_ext, alpha in zip(T_ext_series, HR_ext_series, alpha_list):
        T_int = alpha * T_prev + (1.0 - alpha) * T_ext
        ha_ext = calc_absolute_humidity(T_ext, HR_ext)
        hr_int = calc_relative_humidity(T_int, ha_ext)
        T_int_series.append(round(T_int, 2))
        HR_int_series.append(round(hr_int, 2))
        T_prev = T_int

    return T_int_series, HR_int_series


def fill_nulls_with_warehouse_sim(
    temp_array: Sequence[Optional[float]],
    rh_array: Sequence[Optional[float]],
    region_codes: Sequence[str],
    alphas: Sequence[float],
    start_date: datetime,
) -> Tuple[List[float], List[float]]:
    """Impute missing temperature/humidity entries using simulated regional warehouse climate."""
    T_ext_series: List[float] = []
    HR_ext_series: List[float] = []
    for i in range(len(temp_array)):
        current_date = start_date + timedelta(days=i)
        region = region_codes[i] if i < len(region_codes) else "PT-LVT"
        temp, hum = get_region_weather(region, current_date)
        T_ext_series.append(temp)
        HR_ext_series.append(hum)

    T_int, HR_int = simulate_warehouse_climate(T_ext_series, HR_ext_series, alphas=alphas)
    res_temp = [T_int[i] if t is None else float(t) for i, t in enumerate(temp_array)]
    res_rh = [HR_int[i] if r is None else float(r) for i, r in enumerate(rh_array)]
    return res_temp, res_rh
