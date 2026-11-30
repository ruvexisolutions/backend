"""S2-05 AI Inventory Intelligence API Router (/api/v1/ai/inventory/*)."""

from typing import Any, Dict, Optional
from fastapi import APIRouter, Body, Depends, Query
from sqlalchemy.orm import Session

from app.api.v1.router import get_current_user_and_salon
from app.core.database import get_db
from app.core.models import SalonModel, UserModel
from app.services.insights.periods import PeriodType
from app.services.inventory_intelligence.service import (
    generate_inventory_intelligence,
    get_cached_or_compute_inventory_forecasts,
    get_cached_or_compute_inventory_metrics,
)

inventory_router = APIRouter(
    prefix="/api/v1/ai/inventory",
    tags=["AI Inventory Intelligence"],
)


def _paginate(items: list, limit: int, offset: int) -> list:
    return items[offset : offset + limit]


@inventory_router.get("/overview")
def get_inventory_overview(
    period: PeriodType = Query(default=PeriodType.THIS_MONTH),
    start_date: Optional[str] = Query(default=None, alias="startDate"),
    end_date: Optional[str] = Query(default=None, alias="endDate"),
    branch_id: Optional[str] = Query(default=None, alias="branchId"),
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Returns deterministic salon-wide inventory overview without an AI call."""
    user, salon = context
    data = get_cached_or_compute_inventory_metrics(
        db=db,
        user=user,
        salon=salon,
        period_type=period,
        start_date=start_date,
        end_date=end_date,
        requested_branch_id=branch_id,
    )
    return {
        "salonId": data["salon_id"],
        "scope": data["scope"],
        "branchStockSupported": data["branch_stock_supported"],
        "period": data["period"],
        "overview": data["overview"],
        "dataQuality": data["data_quality"],
        "generatedAt": data["generated_at"],
    }


@inventory_router.get("/low-stock")
def get_inventory_low_stock(
    period: PeriodType = Query(default=PeriodType.THIS_MONTH),
    start_date: Optional[str] = Query(default=None, alias="startDate"),
    end_date: Optional[str] = Query(default=None, alias="endDate"),
    branch_id: Optional[str] = Query(default=None, alias="branchId"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Returns out-of-stock, below-minimum, and low-stock items."""
    user, salon = context
    data = get_cached_or_compute_inventory_metrics(
        db=db,
        user=user,
        salon=salon,
        period_type=period,
        start_date=start_date,
        end_date=end_date,
        requested_branch_id=branch_id,
    )
    low = data["low_stock_items"]
    return {
        "salonId": data["salon_id"],
        "scope": data["scope"],
        "totalCount": len(low),
        "items": _paginate(low, limit, offset),
        "generatedAt": data["generated_at"],
    }


@inventory_router.get("/consumption")
def get_inventory_consumption(
    period: PeriodType = Query(default=PeriodType.THIS_MONTH),
    start_date: Optional[str] = Query(default=None, alias="startDate"),
    end_date: Optional[str] = Query(default=None, alias="endDate"),
    branch_id: Optional[str] = Query(default=None, alias="branchId"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Returns ledger-based consumption trends and movement category breakdown."""
    user, salon = context
    data = get_cached_or_compute_inventory_metrics(
        db=db,
        user=user,
        salon=salon,
        period_type=period,
        start_date=start_date,
        end_date=end_date,
        requested_branch_id=branch_id,
    )
    return {
        "salonId": data["salon_id"],
        "scope": data["scope"],
        "period": data["period"],
        "dailyConsumption": data["daily_consumption"],
        "movementSummary": data["movement_summary"],
        "items": _paginate(data["items"], limit, offset),
        "generatedAt": data["generated_at"],
    }


@inventory_router.get("/slow-moving")
def get_inventory_slow_moving(
    period: PeriodType = Query(default=PeriodType.THIS_MONTH),
    branch_id: Optional[str] = Query(default=None, alias="branchId"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Returns slow-moving items (excluding newly added insufficient-history items)."""
    user, salon = context
    data = get_cached_or_compute_inventory_metrics(
        db=db, user=user, salon=salon, period_type=period, requested_branch_id=branch_id
    )
    slow = data["slow_moving_items"]
    return {
        "salonId": data["salon_id"],
        "scope": data["scope"],
        "totalCount": len(slow),
        "items": _paginate(slow, limit, offset),
        "generatedAt": data["generated_at"],
    }


@inventory_router.get("/overstock")
def get_inventory_overstock(
    period: PeriodType = Query(default=PeriodType.THIS_MONTH),
    branch_id: Optional[str] = Query(default=None, alias="branchId"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Returns conservative overstock items."""
    user, salon = context
    data = get_cached_or_compute_inventory_metrics(
        db=db, user=user, salon=salon, period_type=period, requested_branch_id=branch_id
    )
    over = data["overstock_items"]
    return {
        "salonId": data["salon_id"],
        "scope": data["scope"],
        "totalCount": len(over),
        "items": _paginate(over, limit, offset),
        "generatedAt": data["generated_at"],
    }


@inventory_router.get("/forecast")
def get_inventory_forecast(
    horizon_days: int = Query(default=14, alias="horizonDays"),
    branch_id: Optional[str] = Query(default=None, alias="branchId"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Returns deterministic stock depletion forecasts and holdout backtest metrics."""
    user, salon = context
    forecasts = get_cached_or_compute_inventory_forecasts(
        db=db,
        user=user,
        salon=salon,
        horizon_days=horizon_days,
        requested_branch_id=branch_id,
    )
    return {
        "salonId": salon.id,
        "scope": "salon_wide",
        "horizonDays": horizon_days,
        "totalCount": len(forecasts),
        "forecasts": _paginate(forecasts, limit, offset),
    }


@inventory_router.get("/recommendations")
def get_inventory_reorder_recommendations(
    period: PeriodType = Query(default=PeriodType.THIS_MONTH),
    branch_id: Optional[str] = Query(default=None, alias="branchId"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Returns deterministic reorder review suggestions with explicit missing assumptions."""
    user, salon = context
    data = get_cached_or_compute_inventory_metrics(
        db=db, user=user, salon=salon, period_type=period, requested_branch_id=branch_id
    )
    recs = data["reorder_recommendations"]
    return {
        "salonId": data["salon_id"],
        "scope": data["scope"],
        "totalCount": len(recs),
        "recommendations": _paginate(recs, limit, offset),
        "generatedAt": data["generated_at"],
    }


@inventory_router.post("/generate")
def generate_ai_inventory_intelligence(
    payload: Dict[str, Any] = Body(default={}),
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """
    Generates combined deterministic inventory analytics, depletion forecasts,
    reorder suggestions, and S2-01 AIOrchestrator advisory commentary.
    """
    user, salon = context
    period_raw = payload.get("period", "this_month")
    try:
        period = PeriodType(period_raw)
    except Exception:
        period = PeriodType.THIS_MONTH

    start_date = payload.get("startDate")
    end_date = payload.get("endDate")
    branch_id = payload.get("branchId")
    horizon_days = int(payload.get("horizonDays", 14) or 14)
    force_refresh = bool(payload.get("forceRefresh", False))

    data = generate_inventory_intelligence(
        db=db,
        user=user,
        salon=salon,
        period_type=period,
        start_date=start_date,
        end_date=end_date,
        requested_branch_id=branch_id,
        horizon_days=horizon_days,
        force_refresh=force_refresh,
    )
    return {
        "salonId": data["salon_id"],
        "scope": data["scope"],
        "branchStockSupported": data["branch_stock_supported"],
        "period": data["period"],
        "overview": data["overview"],
        "lowStockItems": data["low_stock_items"][:25],
        "slowMovingItems": data["slow_moving_items"][:25],
        "overstockItems": data["overstock_items"][:25],
        "dailyConsumption": data["daily_consumption"],
        "movementSummary": data["movement_summary"],
        "reorderRecommendations": data["reorder_recommendations"][:25],
        "forecasts": data["forecasts"][:25],
        "aiInsights": data.get("ai_insights"),
        "aiProvider": data.get("ai_provider"),
        "aiAvailable": data.get("ai_available", False),
        "aiError": data.get("ai_error"),
        "dataQuality": data["data_quality"],
        "generatedAt": data["generated_at"],
    }
