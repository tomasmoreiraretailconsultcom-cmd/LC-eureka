"""Pydantic API schemas matching the LifecycleDataRequest / ForecastResponse contract."""

from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel


class InitialMetrics(BaseModel):
    soluble_solids_brix: Optional[float] = None
    caliber_mm: Optional[float] = None
    handling_damage: Optional[float] = 0.0
    quality_score: Optional[int] = None
    waste_kg: Optional[float] = None
    expiration_date: Optional[str] = None
    firmness: Optional[float] = None
    acidity: Optional[float] = None


class LotIdentification(BaseModel):
    lot_id: int
    batch_id: str
    culture_name: str
    fruit_type: str
    producer: str
    current_owner: str
    current_owner_type: Optional[str] = "Retailer (Grocery Store)"
    harvest_date: str
    initial_quantity_kg: float
    current_stock_kg: float
    delivered_quantity_kg: float
    initial_metrics: InitialMetrics


class DailyReading(BaseModel):
    date: str
    temperature_celsius: Optional[float] = None
    humidity_percent: Optional[float] = None
    ethylene_ppm: Optional[float] = None
    source: str = "SENSOR"


class WarehouseHistory(BaseModel):
    warehouse_id: int
    warehouse_location: str
    region: str
    meteo_source: str
    total_days_recorded: int
    starting_date: Optional[str] = None
    packaging_method: Optional[str] = "bulk"
    daily_readings: List[DailyReading] = []


class LifecycleDataRequest(BaseModel):
    version: str = "1.0"
    export_metadata: Dict[str, Any] = {}
    lot_identification: LotIdentification
    plantation_origin: Dict[str, Any] = {}
    plantation_agricultural_events: List[Any] = []
    current_warehouse: Dict[str, Any] = {}
    meteorology_and_imputation_strategy: Dict[str, Any] = {}
    blockchain_ledger: Dict[str, Any] = {}
    transport_and_logistics: List[Any] = []
    sensor_history_by_warehouse: List[WarehouseHistory]
    plot_info: bool = True


class ForecastResponse(BaseModel):
    service: Literal["inference"] = "inference"
    client_id: str
    store_id: str
    algorithm: Literal["ode_academic", "ode_new", "lstm_onnx"]
    product_id: str
    quality_index: float
    commercial_lifetime_remaining: float
    biological_lifetime_remaining: float
    point_a_day: float
    point_b_day: float
    firmness: float
    brix: float
    cold_injury_alert: bool = False
    continuous_data: Optional[Dict[str, Any]] = None
