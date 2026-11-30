"""Deterministic, explainable S2-05 Stock Depletion Forecasting & Backtesting.

Method: rolling_daily_consumption_baseline v1.0.0
- Uses only consumption ledger movements (SALE, SERVICE_CONSUMPTION, MANUAL_CONSUMPTION).
- Administrative adjustments, transfers, damages, and restocks are excluded from demand.
- Enforces strict data sufficiency (>= 14 days history span and >= 3 consumption events).
- Returns 'insufficient_data' cleanly when unmet (no fabricated stockout dates).
- Executes holdout backtesting (most recent 7 days) when >= 21 days of history exist,
  reporting MAE, WAPE (%), Bias, and comparison vs a flat-mean baseline.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.core.models import InventoryLedgerModel, InventoryModel, SalonModel
from app.services.insights.periods import DEFAULT_SALON_TIMEZONE
from app.services.inventory_intelligence.config import (
    BACKTEST_HOLDOUT_DAYS,
    BACKTEST_MIN_DAYS,
    CONSUMPTION_CATEGORIES,
    FORECAST_METHOD_ID,
    FORECAST_METHOD_VERSION,
    LOOKBACK_HISTORY_DAYS,
    MIN_CONSUMPTION_EVENTS_FOR_FORECAST,
    MIN_HISTORY_DAYS_FOR_FORECAST,
    SUPPORTED_HORIZONS,
)
from app.services.inventory_intelligence.metrics import classify_ledger_reason
from app.services.inventory_intelligence.schemas import (
    BacktestSummary,
    ProductDepletionForecast,
)


def _local_date(dt_utc: Optional[datetime], tz: ZoneInfo) -> Optional[date]:
    if dt_utc is None:
        return None
    if dt_utc.tzinfo is not None:
        dt_utc = dt_utc.astimezone(timezone.utc).replace(tzinfo=None)
    return dt_utc.replace(tzinfo=timezone.utc).astimezone(tz).date()


def _weighted_daily_rate(
    daily_counts: Dict[date, int],
    history_start: date,
    history_end: date,
) -> float:
    """Compute weighted recent consumption (last 14d weighted 2x when >= 28d exist)."""
    span = (history_end - history_start).days + 1
    if span <= 0:
        return 0.0
    vals = [daily_counts.get(history_start + timedelta(days=i), 0) for i in range(span)]
    if span >= 28:
        recent = sum(vals[-14:]) / 14.0
        older = sum(vals[:-14]) / max(1, len(vals) - 14)
        return round((recent * 0.65) + (older * 0.35), 4)
    return round(sum(vals) / span, 4)


def _run_item_backtest(
    daily_counts: Dict[date, int],
    history_start: date,
    history_end: date,
) -> BacktestSummary:
    span = (history_end - history_start).days + 1
    if span < BACKTEST_MIN_DAYS:
        return BacktestSummary(
            executed=False,
            training_days=span,
            evaluation_days=0,
            notes=f"Backtesting requires >= {BACKTEST_MIN_DAYS} days of history (found {span}).",
        )

    eval_start = history_end - timedelta(days=BACKTEST_HOLDOUT_DAYS - 1)
    train_end = eval_start - timedelta(days=1)
    train_days = (train_end - history_start).days + 1

    pred_rate = _weighted_daily_rate(daily_counts, history_start, train_end)
    train_vals = [daily_counts.get(history_start + timedelta(days=i), 0) for i in range(train_days)]
    flat_rate = sum(train_vals) / len(train_vals) if train_vals else 0.0

    abs_errs: List[float] = []
    signed_errs: List[float] = []
    flat_errs: List[float] = []
    actual_sum = 0

    for i in range(BACKTEST_HOLDOUT_DAYS):
        d = eval_start + timedelta(days=i)
        actual = daily_counts.get(d, 0)
        actual_sum += actual
        err = pred_rate - actual
        abs_errs.append(abs(err))
        signed_errs.append(err)
        flat_errs.append(abs(flat_rate - actual))

    mae = round(sum(abs_errs) / BACKTEST_HOLDOUT_DAYS, 3)
    flat_mae = round(sum(flat_errs) / BACKTEST_HOLDOUT_DAYS, 3)
    bias = round(sum(signed_errs) / BACKTEST_HOLDOUT_DAYS, 3)
    wape = round(sum(abs_errs) * 100.0 / actual_sum, 2) if actual_sum > 0 else None

    return BacktestSummary(
        executed=True,
        training_days=train_days,
        evaluation_days=BACKTEST_HOLDOUT_DAYS,
        mae=mae,
        wape_percent=wape,
        bias=bias,
        flat_baseline_mae=flat_mae,
        outperforms_flat_baseline=mae <= flat_mae,
        notes="Holdout evaluation on most recent 7 days vs flat daily mean baseline.",
    )


def compute_inventory_depletion_forecasts(
    db: Session,
    salon: SalonModel,
    horizon_days: int = 14,
    tz_name: str = DEFAULT_SALON_TIMEZONE,
    now_utc: Optional[datetime] = None,
) -> List[Dict]:
    """Compute deterministic depletion forecasts for all inventory items in salon."""
    if horizon_days not in SUPPORTED_HORIZONS:
        horizon_days = 14

    now = now_utc or datetime.now(timezone.utc).replace(tzinfo=None)
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        tz = ZoneInfo(DEFAULT_SALON_TIMEZONE)

    today_local = now.replace(tzinfo=timezone.utc).astimezone(tz).date()
    history_end = today_local - timedelta(days=1)
    lookback_start = history_end - timedelta(days=LOOKBACK_HISTORY_DAYS - 1)

    items: List[InventoryModel] = (
        db.query(InventoryModel)
        .filter(InventoryModel.salon_id == salon.id)
        .order_by(InventoryModel.name.asc())
        .all()
    )
    ledger_entries: List[InventoryLedgerModel] = (
        db.query(InventoryLedgerModel)
        .filter(InventoryLedgerModel.salon_id == salon.id)
        .all()
    )

    by_item: Dict[str, List[InventoryLedgerModel]] = defaultdict(list)
    for ev in ledger_entries:
        by_item[ev.item_id].append(ev)

    forecasts: List[Dict] = []

    for item in items:
        curr_stock = int(item.current_stock or 0)
        unit_label = (item.unit or "unit").strip() or "unit"
        daily_counts: Counter = Counter()
        observed_dates: List[date] = []
        consumption_events = 0

        for ev in by_item.get(item.id, []):
            cat = classify_ledger_reason(ev.reason, int(ev.change_qty or 0))
            qty = int(ev.change_qty or 0)
            if cat not in CONSUMPTION_CATEGORIES or qty >= 0:
                continue
            d = _local_date(ev.created_at, tz)
            if d and lookback_start <= d <= history_end:
                daily_counts[d] += abs(qty)
                observed_dates.append(d)
                consumption_events += 1

        if observed_dates:
            earliest = min(observed_dates)
            history_start = max(lookback_start, earliest)
            span_days = (history_end - history_start).days + 1
        else:
            history_start = lookback_start
            span_days = 0

        warnings: List[str] = [
            "Depletion forecast is a deterministic projection assuming stable consumption; supplier deliveries and promotions are not modeled."
        ]

        if span_days < MIN_HISTORY_DAYS_FOR_FORECAST or consumption_events < MIN_CONSUMPTION_EVENTS_FOR_FORECAST:
            warnings.insert(
                0,
                f"Insufficient consumption history: requires >= {MIN_HISTORY_DAYS_FOR_FORECAST} days span and >= {MIN_CONSUMPTION_EVENTS_FOR_FORECAST} consumption events (found {span_days} days, {consumption_events} events).",
            )
            fc = ProductDepletionForecast(
                item_id=item.id,
                sku=item.sku or "",
                name=item.name,
                unit=unit_label,
                horizon_days=horizon_days,
                status="insufficient_data",
                sufficient_data=False,
                current_stock=curr_stock,
                avg_daily_consumption=0.0,
                projected_consumption=None,
                projected_ending_stock=None,
                estimated_days_until_stockout=None,
                estimated_stockout_date=None,
                method_id=FORECAST_METHOD_ID,
                method_version=FORECAST_METHOD_VERSION,
                history_days_covered=span_days,
                consumption_events_count=consumption_events,
                backtest=BacktestSummary(
                    executed=False,
                    training_days=span_days,
                    evaluation_days=0,
                    notes="Backtest skipped due to insufficient history.",
                ),
                warnings=warnings,
                generated_at=now.isoformat() + "Z",
            )
            forecasts.append(fc.model_dump())
            continue

        rate = _weighted_daily_rate(daily_counts, history_start, history_end)
        proj_cons = round(rate * horizon_days, 2)
        proj_end = round(max(0.0, curr_stock - proj_cons), 2)

        est_days_out: Optional[float] = None
        est_stockout_date: Optional[str] = None
        if curr_stock <= 0:
            est_days_out = 0.0
            est_stockout_date = today_local.strftime("%Y-%m-%d")
        elif rate > 0:
            est_days_out = round(curr_stock / rate, 1)
            est_stockout_date = (today_local + timedelta(days=int(round(est_days_out)))).strftime("%Y-%m-%d")

        backtest = _run_item_backtest(daily_counts, history_start, history_end)

        fc = ProductDepletionForecast(
            item_id=item.id,
            sku=item.sku or "",
            name=item.name,
            unit=unit_label,
            horizon_days=horizon_days,
            status="available",
            sufficient_data=True,
            current_stock=curr_stock,
            avg_daily_consumption=round(rate, 3),
            projected_consumption=proj_cons,
            projected_ending_stock=proj_end,
            estimated_days_until_stockout=est_days_out,
            estimated_stockout_date=est_stockout_date,
            method_id=FORECAST_METHOD_ID,
            method_version=FORECAST_METHOD_VERSION,
            history_days_covered=span_days,
            consumption_events_count=consumption_events,
            backtest=backtest,
            warnings=warnings,
            generated_at=now.isoformat() + "Z",
        )
        forecasts.append(fc.model_dump())

    return forecasts
