"""Centralized configuration, status taxonomy, and thresholds for S2-04 Appointment Intelligence."""

COMPLETED_STATUSES: frozenset = frozenset({"completed"})
CONFIRMED_STATUSES: frozenset = frozenset({"confirmed"})
PENDING_STATUSES: frozenset = frozenset({"pending"})
IN_PROGRESS_STATUSES: frozenset = frozenset({"in_progress", "checked_in"})
CANCELLED_STATUSES: frozenset = frozenset({"cancelled"})
RESCHEDULED_STATUSES: frozenset = frozenset({"rescheduled"})
NO_SHOW_STATUSES: frozenset = frozenset({"no_show", "no-show"})

# Active scheduled demand excludes cancelled and superseded/rescheduled rows
EXCLUDED_FROM_DEMAND_STATUSES: frozenset = CANCELLED_STATUSES | RESCHEDULED_STATUSES

# Forecasting & backtesting sufficiency thresholds
FORECAST_METHOD_ID: str = "weekday_weighted_rolling_baseline"
FORECAST_METHOD_VERSION: str = "1.0.0"
MIN_HISTORY_DAYS_FOR_FORECAST: int = 14
MIN_HISTORY_DAYS_FOR_30D: int = 28
MIN_APPOINTMENTS_FOR_FORECAST: int = 10
LOOKBACK_HISTORY_DAYS: int = 56
BACKTEST_MIN_DAYS: int = 21
BACKTEST_HOLDOUT_DAYS: int = 7
SUPPORTED_HORIZONS: tuple = (7, 14, 30)

# Cache TTLs (seconds)
METRICS_CACHE_TTL_SECONDS: int = 120
FORECAST_CACHE_TTL_SECONDS: int = 300
AI_CACHE_TTL_SECONDS: int = 300

# Peak / low demand thresholds
DEFAULT_OPEN_HOUR: int = 10
DEFAULT_CLOSE_HOUR: int = 21
