"""Deterministic, explainable S2-04 Appointment Demand Forecasting & Backtesting.

Method: weekday_weighted_rolling_baseline v1.0.0
- Uses active scheduled appointments (excludes cancelled & rescheduled rows).
- Computes per-weekday historical averages over the lookback window (up to 56 days).
- Applies a bounded recent-trend multiplier (last 14 days vs prior 14 days, clamped [0.75, 1.35])
  when >= 28 days of history exist; otherwise 1.0.
- Enforces strict data sufficiency checks (>= 14 days span and >= 10 appointments;
  30-day horizon requires >= 28 days). Returns 'insufficient_data' cleanly when unmet.
- Executes holdout backtesting (last 7 days) when >= 21 days of history exist, reporting
  MAE, WAPE (%), Bias, and comparison against a flat daily-mean baseline.
"""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.core.models import AppointmentModel, SalonModel
from app.services.appointment_intelligence.config import (
    BACKTEST_HOLDOUT_DAYS,
    BACKTEST_MIN_DAYS,
    EXCLUDED_FROM_DEMAND_STATUSES,
    FORECAST_METHOD_ID,
    FORECAST_METHOD_VERSION,
    LOOKBACK_HISTORY_DAYS,
    MIN_APPOINTMENTS_FOR_FORECAST,
    MIN_HISTORY_DAYS_FOR_30D,
    MIN_HISTORY_DAYS_FOR_FORECAST,
    SUPPORTED_HORIZONS,
)
from app.services.appointment_intelligence.schemas import (
    AppointmentDemandForecast,
    BacktestSummary,
    ForecastDayPoint,
)
from app.services.insights.periods import DEFAULT_SALON_TIMEZONE


_WEEKDAY_NAMES = [
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
]


def _predict_from_daily_counts(
    daily_counts: Dict[date, int],
    history_start: date,
    history_end: date,
    forecast_start: date,
    horizon_days: int,
) -> tuple[List[ForecastDayPoint], Dict[int, float], float]:
    """Core deterministic predictor operating on a closed historical date range."""
    wd_totals: Counter = Counter()
    wd_days: Counter = Counter()

    total_days = (history_end - history_start).days + 1
    all_hist_counts: List[int] = []
    for i in range(max(0, total_days)):
        d = history_start + timedelta(days=i)
        c = daily_counts.get(d, 0)
        all_hist_counts.append(c)
        wd_totals[d.weekday()] += c
        wd_days[d.weekday()] += 1

    overall_avg = (sum(all_hist_counts) / len(all_hist_counts)) if all_hist_counts else 0.0
    wd_avg: Dict[int, float] = {
        wd: (wd_totals[wd] / wd_days[wd]) if wd_days[wd] > 0 else overall_avg
        for wd in range(7)
    }

    # Bounded trend multiplier when >= 28 days exist
    trend_mult = 1.0
    if len(all_hist_counts) >= 28:
        recent_14 = sum(all_hist_counts[-14:]) / 14.0
        prior_14 = sum(all_hist_counts[-28:-14]) / 14.0
        if prior_14 > 0:
            raw_mult = recent_14 / prior_14
            trend_mult = round(max(0.75, min(1.35, raw_mult)), 3)

    points: List[ForecastDayPoint] = []
    for i in range(horizon_days):
        fd = forecast_start + timedelta(days=i)
        wd = fd.weekday()
        base = wd_avg[wd]
        pred = round(max(0.0, base * trend_mult), 2)
        points.append(
            ForecastDayPoint(
                date=fd.strftime("%Y-%m-%d"),
                weekday=_WEEKDAY_NAMES[wd],
                predicted_appointments=pred,
                historical_weekday_avg=round(base, 2),
            )
        )
    return points, wd_avg, trend_mult


def _run_backtest(
    daily_counts: Dict[date, int],
    history_start: date,
    history_end: date,
) -> BacktestSummary:
    span_days = (history_end - history_start).days + 1
    if span_days < BACKTEST_MIN_DAYS:
        return BacktestSummary(
            executed=False,
            training_days=span_days,
            evaluation_days=0,
            notes=f"Backtesting requires at least {BACKTEST_MIN_DAYS} days of history (found {span_days}).",
        )

    eval_start = history_end - timedelta(days=BACKTEST_HOLDOUT_DAYS - 1)
    train_end = eval_start - timedelta(days=1)
    train_days = (train_end - history_start).days + 1

    preds, _, _ = _predict_from_daily_counts(
        daily_counts=daily_counts,
        history_start=history_start,
        history_end=train_end,
        forecast_start=eval_start,
        horizon_days=BACKTEST_HOLDOUT_DAYS,
    )

    # Flat baseline (mean daily count over training window)
    train_counts = [
        daily_counts.get(history_start + timedelta(days=i), 0)
        for i in range(train_days)
    ]
    flat_mean = sum(train_counts) / len(train_counts) if train_counts else 0.0

    abs_errors: List[float] = []
    signed_errors: List[float] = []
    flat_abs_errors: List[float] = []
    actual_sum = 0

    for idx, pt in enumerate(preds):
        d = eval_start + timedelta(days=idx)
        actual = daily_counts.get(d, 0)
        actual_sum += actual
        err = pt.predicted_appointments - actual
        abs_errors.append(abs(err))
        signed_errors.append(err)
        flat_abs_errors.append(abs(flat_mean - actual))

    mae = round(sum(abs_errors) / len(abs_errors), 3)
    flat_mae = round(sum(flat_abs_errors) / len(flat_abs_errors), 3)
    bias = round(sum(signed_errors) / len(signed_errors), 3)
    wape = round((sum(abs_errors) * 100.0 / actual_sum), 2) if actual_sum > 0 else None

    return BacktestSummary(
        executed=True,
        training_days=train_days,
        evaluation_days=BACKTEST_HOLDOUT_DAYS,
        mae=mae,
        wape_percent=wape,
        bias=bias,
        flat_baseline_mae=flat_mae,
        outperforms_flat_baseline=mae <= flat_mae,
        notes="Holdout evaluation on most recent 7 days using weekday-weighted rolling baseline vs flat mean.",
    )


def compute_appointment_demand_forecast(
    db: Session,
    salon: SalonModel,
    effective_branch_id: Optional[str],
    is_branch_scoped: bool,
    horizon_days: int = 7,
    tz_name: str = DEFAULT_SALON_TIMEZONE,
    now_utc: Optional[datetime] = None,
) -> AppointmentDemandForecast:
    """Compute deterministic demand forecast and backtest for horizon_days (7, 14, or 30)."""
    if horizon_days not in SUPPORTED_HORIZONS:
        horizon_days = 7

    now = now_utc or datetime.now(timezone.utc).replace(tzinfo=None)
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        tz = ZoneInfo(DEFAULT_SALON_TIMEZONE)

    today_local = now.replace(tzinfo=timezone.utc).astimezone(tz).date()
    history_end = today_local - timedelta(days=1)
    lookback_start = history_end - timedelta(days=LOOKBACK_HISTORY_DAYS - 1)
    forecast_start = today_local

    all_appts: List[AppointmentModel] = (
        db.query(AppointmentModel)
        .filter(AppointmentModel.salon_id == salon.id)
        .all()
    )
    if is_branch_scoped and effective_branch_id is not None:
        all_appts = [a for a in all_appts if (a.branch_id or "") == effective_branch_id]

    daily_counts: Counter = Counter()
    observed_dates: List[date] = []
    for a in all_appts:
        st = (a.status or "").strip().lower()
        if st in EXCLUDED_FROM_DEMAND_STATUSES:
            continue
        raw_d = (a.date or "").strip()
        if not raw_d:
            continue
        try:
            d = datetime.strptime(raw_d, "%Y-%m-%d").date()
        except Exception:
            continue
        if lookback_start <= d <= history_end:
            daily_counts[d] += 1
            observed_dates.append(d)

    total_hist_appts = sum(daily_counts.values())
    if observed_dates:
        earliest_observed = min(observed_dates)
        history_start = max(lookback_start, earliest_observed)
        history_span_days = (history_end - history_start).days + 1
    else:
        history_start = lookback_start
        history_span_days = 0

    min_days_needed = (
        MIN_HISTORY_DAYS_FOR_30D if horizon_days == 30 else MIN_HISTORY_DAYS_FOR_FORECAST
    )
    limitations: List[str] = [
        "Forecast is a deterministic statistical estimate based on historical scheduled demand; external events, holidays, and promotions are not modeled.",
        "Prediction intervals are omitted where sample size does not support parametric intervals.",
    ]

    if history_span_days < min_days_needed or total_hist_appts < MIN_APPOINTMENTS_FOR_FORECAST:
        limitations.insert(
            0,
            f"Insufficient historical data for {horizon_days}-day forecast: requires >= {min_days_needed} days span and >= {MIN_APPOINTMENTS_FOR_FORECAST} active appointments (found {history_span_days} days, {total_hist_appts} appointments).",
        )
        return AppointmentDemandForecast(
            horizon_days=horizon_days,
            status="insufficient_data",
            sufficient_data=False,
            method_id=FORECAST_METHOD_ID,
            method_version=FORECAST_METHOD_VERSION,
            predicted_total_appointments=None,
            historical_baseline_total=None,
            trend_multiplier=None,
            history_days_covered=history_span_days,
            history_appointments_count=total_hist_appts,
            daily_forecast=[],
            weekday_forecast={},
            backtest=BacktestSummary(
                executed=False,
                training_days=history_span_days,
                evaluation_days=0,
                notes="Backtest skipped due to insufficient history.",
            ),
            limitations=limitations,
            generated_at=now.isoformat() + "Z",
        )

    points, wd_avg, trend_mult = _predict_from_daily_counts(
        daily_counts=daily_counts,
        history_start=history_start,
        history_end=history_end,
        forecast_start=forecast_start,
        horizon_days=horizon_days,
    )
    backtest = _run_backtest(
        daily_counts=daily_counts,
        history_start=history_start,
        history_end=history_end,
    )

    predicted_total = round(sum(p.predicted_appointments for p in points), 2)
    baseline_total = round(sum(p.historical_weekday_avg for p in points), 2)
    weekday_forecast = {_WEEKDAY_NAMES[i]: round(wd_avg[i] * trend_mult, 2) for i in range(7)}

    return AppointmentDemandForecast(
        horizon_days=horizon_days,
        status="available",
        sufficient_data=True,
        method_id=FORECAST_METHOD_ID,
        method_version=FORECAST_METHOD_VERSION,
        predicted_total_appointments=predicted_total,
        historical_baseline_total=baseline_total,
        trend_multiplier=trend_mult,
        history_days_covered=history_span_days,
        history_appointments_count=total_hist_appts,
        daily_forecast=points,
        weekday_forecast=weekday_forecast,
        backtest=backtest,
        limitations=limitations,
        generated_at=now.isoformat() + "Z",
    )
