"""Centralized configuration, movement classifications, and thresholds for S2-05 Inventory Intelligence."""

from enum import Enum


class MovementCategory(str, Enum):
    SALE = "sale"                               # POS retail sale outflow
    SERVICE_CONSUMPTION = "service_consumption" # Service-linked outflow
    MANUAL_CONSUMPTION = "manual_consumption"   # Explicit manual consumption
    REFUND_RESTOCK = "refund_restock"           # Refund-related stock restoration
    RESTOCK = "restock"                         # New stock receipt / manual restock
    ADJUSTMENT = "adjustment"                   # Administrative correction (excluded from demand)
    DAMAGE = "damage"                           # Damaged / expired / wastage (tracked separately)
    TRANSFER = "transfer"                       # Transfer (excluded from demand)
    OTHER = "other"


# Categories treated as actual customer/service consumption outflow
CONSUMPTION_CATEGORIES: frozenset = frozenset({
    MovementCategory.SALE,
    MovementCategory.SERVICE_CONSUMPTION,
    MovementCategory.MANUAL_CONSUMPTION,
})

# Categories excluded from consumption (administrative or non-demand)
NON_DEMAND_CATEGORIES: frozenset = frozenset({
    MovementCategory.ADJUSTMENT,
    MovementCategory.TRANSFER,
    MovementCategory.RESTOCK,
})

# Slow-moving & overstock rules
SLOW_MOVING_WINDOW_DAYS: int = 30
MIN_AGE_DAYS_FOR_SLOW_MOVING: int = 14
OVERSTOCK_THRESHOLD_MULTIPLIER: int = 4
OVERSTOCK_MIN_UNITS_FALLBACK: int = 20

# Forecasting & backtesting sufficiency thresholds
FORECAST_METHOD_ID: str = "rolling_daily_consumption_baseline"
FORECAST_METHOD_VERSION: str = "1.0.0"
MIN_HISTORY_DAYS_FOR_FORECAST: int = 14
MIN_CONSUMPTION_EVENTS_FOR_FORECAST: int = 3
LOOKBACK_HISTORY_DAYS: int = 56
BACKTEST_MIN_DAYS: int = 21
BACKTEST_HOLDOUT_DAYS: int = 7
SUPPORTED_HORIZONS: tuple = (7, 14, 30)

# Reorder suggestion defaults (always surfaced as explicit assumptions)
ASSUMED_DEFAULT_LEAD_TIME_DAYS: int = 7
ASSUMED_SAFETY_DAYS: int = 3

# Cache TTLs (seconds)
METRICS_CACHE_TTL_SECONDS: int = 120
FORECAST_CACHE_TTL_SECONDS: int = 300
AI_CACHE_TTL_SECONDS: int = 300
