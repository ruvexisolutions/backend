"""Deterministic, Decimal-safe S2-05 Inventory Intelligence Analytics Engine.

Ownership & Scope Rules:
- InventoryModel has salon_id only (no branch_id); physical stock is salon-wide.
- Never divides salon stock across branches to manufacture branch stock.
- Never mixes incompatible units of measurement into a single sum; uses units_by_unit.
- Never treats administrative adjustments or transfers as customer consumption.
- Never exposes cost_price, supplier, or performed_by PII in AI payloads.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.core.models import InventoryLedgerModel, InventoryModel, SalonModel
from app.services.insights.periods import DEFAULT_SALON_TIMEZONE, ReportingPeriod
from app.services.inventory_intelligence.config import (
    ASSUMED_DEFAULT_LEAD_TIME_DAYS,
    ASSUMED_SAFETY_DAYS,
    CONSUMPTION_CATEGORIES,
    MIN_AGE_DAYS_FOR_SLOW_MOVING,
    MovementCategory,
    OVERSTOCK_MIN_UNITS_FALLBACK,
    OVERSTOCK_THRESHOLD_MULTIPLIER,
    SLOW_MOVING_WINDOW_DAYS,
)
from app.services.inventory_intelligence.schemas import (
    DailyConsumptionPoint,
    InventoryDataQualityInfo,
    InventoryOverview,
    MovementSummaryByCategory,
    ProductStockIntelligenceItem,
    ReorderRecommendationItem,
)

_TWO_PLACES = Decimal("0.01")


def _dec(val: Any) -> Decimal:
    try:
        return Decimal(str(val if val is not None else 0))
    except Exception:
        return Decimal("0")


def _q2(val: Decimal) -> float:
    return float(val.quantize(_TWO_PLACES, rounding=ROUND_HALF_UP))


def classify_ledger_reason(reason: Optional[str], change_qty: int) -> MovementCategory:
    """Classify InventoryLedgerModel.reason into authoritative movement category."""
    r = (reason or "").strip().lower()
    if r.startswith("sale_invoice_") or r == "sale":
        return MovementCategory.SALE
    if r.startswith("service_consumption_") or "service_consumption" in r:
        return MovementCategory.SERVICE_CONSUMPTION
    if r.startswith("refund restock") or "refund_restock" in r:
        return MovementCategory.REFUND_RESTOCK
    if "transfer" in r:
        return MovementCategory.TRANSFER
    if "damage" in r or "expired" in r or "wastage" in r or "waste" in r:
        return MovementCategory.DAMAGE
    if "adjust" in r or "correction" in r:
        return MovementCategory.ADJUSTMENT
    if "manual_consumption" in r or "consumption" in r:
        return MovementCategory.MANUAL_CONSUMPTION
    if "restock" in r or "receipt" in r or "purchase" in r:
        return MovementCategory.RESTOCK
    if change_qty > 0:
        return MovementCategory.RESTOCK
    return MovementCategory.OTHER


def _parse_date_str(raw: Optional[str]) -> Optional[datetime]:
    if not raw:
        return None
    s = str(raw).strip().replace("Z", "")
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(s[:26], fmt)
        except Exception:
            continue
    return None


def _local_date_str(dt_utc: Optional[datetime], tz_name: str) -> Optional[str]:
    if dt_utc is None:
        return None
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        tz = ZoneInfo(DEFAULT_SALON_TIMEZONE)
    if dt_utc.tzinfo is not None:
        dt_utc = dt_utc.astimezone(timezone.utc).replace(tzinfo=None)
    return dt_utc.replace(tzinfo=timezone.utc).astimezone(tz).strftime("%Y-%m-%d")


def compute_inventory_intelligence_data(
    db: Session,
    salon: SalonModel,
    period: ReportingPeriod,
    is_branch_scoped: bool = False,
    effective_branch_id: Optional[str] = None,
    now_utc: Optional[datetime] = None,
) -> Dict[str, Any]:
    """
    Compute deterministic salon-wide inventory intelligence from InventoryModel
    and InventoryLedgerModel.
    """
    now = now_utc or datetime.now(timezone.utc).replace(tzinfo=None)
    warnings: List[str] = []

    if is_branch_scoped and effective_branch_id:
        warnings.append(
            f"Physical stock is salon-wide (InventoryModel has no branch_id); branch '{effective_branch_id}' does not maintain separate stock quantities."
        )

    items: List[InventoryModel] = (
        db.query(InventoryModel)
        .filter(InventoryModel.salon_id == salon.id)
        .order_by(InventoryModel.name.asc())
        .all()
    )
    ledger_entries: List[InventoryLedgerModel] = (
        db.query(InventoryLedgerModel)
        .filter(InventoryLedgerModel.salon_id == salon.id)
        .order_by(InventoryLedgerModel.created_at.asc())
        .all()
    )

    # Group ledger entries by item_id
    ledger_by_item: Dict[str, List[InventoryLedgerModel]] = defaultdict(list)
    for entry in ledger_entries:
        ledger_by_item[entry.item_id].append(entry)

    # Reporting period span
    p_start = datetime.strptime(period.start_date, "%Y-%m-%d").date()
    p_end = datetime.strptime(period.end_date, "%Y-%m-%d").date()
    period_days = max(1, (p_end - p_start).days + 1)

    units_by_unit: Counter = Counter()
    total_cost_value = Decimal("0")
    missing_cost_count = 0

    out_of_stock_count = 0
    below_min_count = 0
    low_stock_count = 0
    normal_stock_count = 0
    overstock_count = 0
    slow_moving_count = 0
    insufficient_history_count = 0

    product_items: List[ProductStockIntelligenceItem] = []
    reorder_recs: List[ReorderRecommendationItem] = []

    daily_consumed: Counter = Counter()
    daily_restocked: Counter = Counter()
    daily_refund_restocked: Counter = Counter()
    daily_damaged: Counter = Counter()
    category_deltas: Counter = Counter()
    category_counts: Counter = Counter()

    slow_cutoff = now - timedelta(days=SLOW_MOVING_WINDOW_DAYS)

    for item in items:
        curr_stock = int(item.current_stock or 0)
        unit_label = (item.unit or "unit").strip() or "unit"
        units_by_unit[unit_label] += max(0, curr_stock)

        cost_dec = _dec(item.cost_price)
        if cost_dec > Decimal("0"):
            total_cost_value += cost_dec * Decimal(max(0, curr_stock))
        else:
            missing_cost_count += 1

        threshold_source = "configured"
        min_thr = item.min_threshold
        if min_thr is None or min_thr < 0:
            min_thr = 5
            threshold_source = "estimated_default"

        item_ledger = ledger_by_item.get(item.id, [])

        # Accumulate movement stats
        sold_p = svc_p = manual_p = restock_p = refund_p = damage_p = adj_p = 0
        recent_outflow_30d = 0
        last_mv_dt: Optional[datetime] = None
        first_mv_dt: Optional[datetime] = None

        for ev in item_ledger:
            cat = classify_ledger_reason(ev.reason, int(ev.change_qty or 0))
            qty = int(ev.change_qty or 0)
            ev_dt = ev.created_at
            if ev_dt is not None:
                if first_mv_dt is None or ev_dt < first_mv_dt:
                    first_mv_dt = ev_dt
                if last_mv_dt is None or ev_dt > last_mv_dt:
                    last_mv_dt = ev_dt

            ev_local_d = _local_date_str(ev_dt, period.timezone_name)
            in_period = bool(ev_local_d and period.start_date <= ev_local_d <= period.end_date)

            if in_period:
                category_deltas[cat.value] += qty
                category_counts[cat.value] += 1

                if cat == MovementCategory.SALE and qty < 0:
                    sold_p += abs(qty)
                    if ev_local_d:
                        daily_consumed[ev_local_d] += abs(qty)
                elif cat == MovementCategory.SERVICE_CONSUMPTION and qty < 0:
                    svc_p += abs(qty)
                    if ev_local_d:
                        daily_consumed[ev_local_d] += abs(qty)
                elif cat == MovementCategory.MANUAL_CONSUMPTION and qty < 0:
                    manual_p += abs(qty)
                    if ev_local_d:
                        daily_consumed[ev_local_d] += abs(qty)
                elif cat == MovementCategory.REFUND_RESTOCK and qty > 0:
                    refund_p += qty
                    if ev_local_d:
                        daily_refund_restocked[ev_local_d] += qty
                elif cat == MovementCategory.RESTOCK and qty > 0:
                    restock_p += qty
                    if ev_local_d:
                        daily_restocked[ev_local_d] += qty
                elif cat == MovementCategory.DAMAGE and qty < 0:
                    damage_p += abs(qty)
                    if ev_local_d:
                        daily_damaged[ev_local_d] += abs(qty)
                elif cat == MovementCategory.ADJUSTMENT:
                    adj_p += qty

            if ev_dt and ev_dt >= slow_cutoff and cat in CONSUMPTION_CATEGORIES and qty < 0:
                recent_outflow_30d += abs(qty)

        gross_consumed = sold_p + svc_p + manual_p
        net_consumed = max(0, gross_consumed - refund_p)
        avg_daily = round(net_consumed / period_days, 3)

        days_since_last: Optional[int] = None
        if last_mv_dt is not None:
            days_since_last = max(0, (now - last_mv_dt).days)

        # Slow-moving vs insufficient history
        restocked_dt = _parse_date_str(item.last_restocked)
        ref_age_dt = first_mv_dt or restocked_dt
        item_age_days = (now - ref_age_dt).days if ref_age_dt else 0

        if not item_ledger and item_age_days < MIN_AGE_DAYS_FOR_SLOW_MOVING:
            slow_status = "insufficient_history"
            insufficient_history_count += 1
        elif recent_outflow_30d == 0 and item_age_days >= MIN_AGE_DAYS_FOR_SLOW_MOVING:
            slow_status = "slow_moving"
            slow_moving_count += 1
        elif not item_ledger:
            slow_status = "insufficient_history"
            insufficient_history_count += 1
        else:
            slow_status = "active"

        # Stock status classification (strictly below 30% of baseline or below configured minThreshold)
        base_stock = int(getattr(item, "baseline_stock", 0) or 0)
        is_below_30_pct = base_stock > 0 and (curr_stock * 100) < (base_stock * 30)
        overstock_cut = max(min_thr * OVERSTOCK_THRESHOLD_MULTIPLIER, OVERSTOCK_MIN_UNITS_FALLBACK)
        if curr_stock <= 0:
            stock_status = "out_of_stock"
            out_of_stock_count += 1
        elif curr_stock < min_thr or is_below_30_pct:
            stock_status = "below_min"
            below_min_count += 1
        elif curr_stock == min_thr:
            stock_status = "low_stock"
            low_stock_count += 1
        elif curr_stock >= overstock_cut and recent_outflow_30d <= 1:
            stock_status = "overstock"
            overstock_count += 1
        else:
            stock_status = "normal"
            normal_stock_count += 1

        est_days_out: Optional[float] = None
        if avg_daily > 0 and curr_stock > 0:
            est_days_out = round(curr_stock / avg_daily, 1)
        elif curr_stock <= 0:
            est_days_out = 0.0

        p_item = ProductStockIntelligenceItem(
            item_id=item.id,
            sku=item.sku or "",
            name=item.name,
            category=item.category or "General",
            unit=unit_label,
            current_stock=curr_stock,
            min_threshold=min_thr,
            threshold_source=threshold_source,
            stock_status=stock_status,
            slow_moving_status=slow_status,
            total_restocked=restock_p,
            total_sold=sold_p,
            total_service_consumed=svc_p,
            total_refund_restocked=refund_p,
            total_damaged=damage_p,
            total_adjustments=adj_p,
            net_consumption_units=net_consumed,
            avg_daily_consumption=avg_daily,
            days_since_last_movement=days_since_last,
            estimated_days_until_stockout=est_days_out,
            last_restocked=item.last_restocked or None,
            data_complete=len(item_ledger) > 0,
        )
        product_items.append(p_item)

        # Reorder suggestion for low/out-of-stock or fast-depleting items
        if stock_status in ("out_of_stock", "below_min", "low_stock") or (
            est_days_out is not None and est_days_out <= ASSUMED_DEFAULT_LEAD_TIME_DAYS + ASSUMED_SAFETY_DAYS
        ):
            missing_assumptions = [
                f"Lead time not configured on InventoryModel; assumed {ASSUMED_DEFAULT_LEAD_TIME_DAYS} days.",
                f"Safety stock not configured; assumed {ASSUMED_SAFETY_DAYS} days buffer or min_threshold ({min_thr}).",
                "Incoming stock / open purchase orders are not tracked in RUVEXI (assumed 0).",
            ]
            if avg_daily > 0:
                target_stock = max(
                    min_thr * 2,
                    int(round(avg_daily * (ASSUMED_DEFAULT_LEAD_TIME_DAYS + ASSUMED_SAFETY_DAYS) + min_thr)),
                )
            else:
                target_stock = max(min_thr * 2, min_thr + 5)
            suggested_qty = max(0, target_stock - curr_stock)

            if curr_stock <= 0:
                urgency = "critical"
            elif curr_stock < min_thr:
                urgency = "high"
            elif stock_status == "low_stock":
                urgency = "medium"
            else:
                urgency = "low"

            reorder_recs.append(
                ReorderRecommendationItem(
                    item_id=item.id,
                    sku=item.sku or "",
                    name=item.name,
                    unit=unit_label,
                    current_stock=curr_stock,
                    min_threshold=min_thr,
                    avg_daily_consumption=avg_daily,
                    suggested_reorder_qty=suggested_qty,
                    urgency=urgency,
                    missing_assumptions=missing_assumptions,
                    rationale=(
                        f"Current stock ({curr_stock} {unit_label}) is {stock_status.replace('_', ' ')} "
                        f"against threshold {min_thr}; avg consumption {avg_daily}/day."
                    ),
                )
            )

    # Sort reorder urgency
    urgency_rank = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    reorder_recs.sort(key=lambda r: (urgency_rank.get(r.urgency, 9), r.current_stock))

    # Daily consumption series across period
    daily_series: List[DailyConsumptionPoint] = []
    for i in range(period_days):
        d_str = (p_start + timedelta(days=i)).strftime("%Y-%m-%d")
        daily_series.append(
            DailyConsumptionPoint(
                date=d_str,
                units_consumed=daily_consumed.get(d_str, 0),
                units_restocked=daily_restocked.get(d_str, 0),
                units_refund_restocked=daily_refund_restocked.get(d_str, 0),
                units_damaged=daily_damaged.get(d_str, 0),
            )
        )

    movement_summary = [
        MovementSummaryByCategory(
            category=cat.value,
            total_qty_delta=category_deltas.get(cat.value, 0),
            event_count=category_counts.get(cat.value, 0),
            treated_as_consumption=cat in CONSUMPTION_CATEGORIES,
        ).model_dump()
        for cat in MovementCategory
        if category_counts.get(cat.value, 0) > 0
    ]

    if not items:
        warnings.append("No inventory items found for this salon.")
    elif not ledger_entries:
        warnings.append("No stock ledger movements recorded yet; consumption and depletion forecasts are unavailable.")
    if missing_cost_count > 0:
        warnings.append(f"{missing_cost_count} item(s) have missing/zero cost_price; inventory valuation may be incomplete.")

    overview = InventoryOverview(
        total_items=len(items),
        units_by_unit=dict(units_by_unit),
        out_of_stock_count=out_of_stock_count,
        below_min_count=below_min_count,
        low_stock_count=low_stock_count,
        normal_stock_count=normal_stock_count,
        overstock_count=overstock_count,
        slow_moving_count=slow_moving_count,
        insufficient_history_count=insufficient_history_count,
        estimated_cost_value_inr=_q2(total_cost_value) if items else None,
        cost_value_complete=(missing_cost_count == 0 and len(items) > 0),
    )

    # Privacy-safe AI context: NO cost_price, NO supplier, NO performed_by, NO customer PII
    ai_context = {
        "scope": "salon_wide",
        "period": {"start_date": period.start_date, "end_date": period.end_date},
        "overview": {
            "total_items": overview.total_items,
            "units_by_unit": overview.units_by_unit,
            "out_of_stock_count": overview.out_of_stock_count,
            "below_min_count": overview.below_min_count,
            "low_stock_count": overview.low_stock_count,
            "overstock_count": overview.overstock_count,
            "slow_moving_count": overview.slow_moving_count,
            "insufficient_history_count": overview.insufficient_history_count,
        },
        "low_stock_items": [
            {
                "item_id": p.item_id,
                "name": p.name,
                "unit": p.unit,
                "current_stock": p.current_stock,
                "min_threshold": p.min_threshold,
                "stock_status": p.stock_status,
                "avg_daily_consumption": p.avg_daily_consumption,
                "estimated_days_until_stockout": p.estimated_days_until_stockout,
            }
            for p in product_items
            if p.stock_status in ("out_of_stock", "below_min", "low_stock")
        ][:15],
        "slow_moving_items": [
            {
                "item_id": p.item_id,
                "name": p.name,
                "unit": p.unit,
                "current_stock": p.current_stock,
                "days_since_last_movement": p.days_since_last_movement,
            }
            for p in product_items
            if p.slow_moving_status == "slow_moving"
        ][:10],
        "overstock_items": [
            {
                "item_id": p.item_id,
                "name": p.name,
                "unit": p.unit,
                "current_stock": p.current_stock,
                "min_threshold": p.min_threshold,
            }
            for p in product_items
            if p.stock_status == "overstock"
        ][:10],
    }

    return {
        "salon_id": salon.id,
        "scope": "salon_wide",
        "branch_stock_supported": False,
        "period": {
            "type": period.period_type.value,
            "start_date": period.start_date,
            "end_date": period.end_date,
            "timezone": period.timezone_name,
            "comparison_label": period.comparison_label,
        },
        "overview": overview.model_dump(),
        "items": [p.model_dump() for p in product_items],
        "low_stock_items": [
            p.model_dump() for p in product_items if p.stock_status in ("out_of_stock", "below_min", "low_stock")
        ],
        "slow_moving_items": [
            p.model_dump() for p in product_items if p.slow_moving_status == "slow_moving"
        ],
        "overstock_items": [
            p.model_dump() for p in product_items if p.stock_status == "overstock"
        ],
        "daily_consumption": [d.model_dump() for d in daily_series],
        "movement_summary": movement_summary,
        "reorder_recommendations": [r.model_dump() for r in reorder_recs],
        "ai_context": ai_context,
        "data_quality": InventoryDataQualityInfo(
            is_complete=len(warnings) == 0,
            warnings=warnings,
        ).model_dump(),
        "generated_at": now.isoformat() + "Z",
    }
