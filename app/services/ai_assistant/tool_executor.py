"""Deterministic, authorized, read-only tool executor for S2-06 AI Assistant.

Every tool delegates directly to accepted S2-02 through S2-05 services,
enforces server-side tenant & branch authorization, strips sensitive PII/cost/supplier
fields from LLM summaries, and extracts authoritative VerifiedFact records.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple
from sqlalchemy.orm import Session

from app.core.models import SalonModel, UserModel
from app.services.ai_assistant.config import MAX_TOOL_OUTPUT_BYTES
from app.services.ai_assistant.schemas import ToolCallRequest, VerifiedFact
from app.services.ai_assistant.tool_registry import APPROVED_TOOLS
from app.services.appointment_intelligence.service import (
    get_cached_or_compute_appointment_metrics,
    get_cached_or_compute_forecast,
)
from app.services.customer_intelligence.service import (
    get_cached_or_compute_customer_intelligence,
)
from app.services.insights.periods import resolve_reporting_period
from app.services.insights.service import get_cached_or_compute_metrics
from app.services.inventory_intelligence.service import (
    get_cached_or_compute_inventory_forecasts,
    get_cached_or_compute_inventory_metrics,
)


class ToolExecutionError(Exception):
    def __init__(self, tool_name: str, message: str):
        super().__init__(message)
        self.tool_name = tool_name
        self.message = message


def _bound_json(payload: Dict[str, Any]) -> Dict[str, Any]:
    encoded = json.dumps(payload, default=str)
    if len(encoded.encode("utf-8")) <= MAX_TOOL_OUTPUT_BYTES:
        return payload
    return {
        "truncated": True,
        "summary": encoded[: MAX_TOOL_OUTPUT_BYTES - 128],
    }


def _fmt_inr(val: Any) -> str:
    try:
        return f"₹{float(val):,.2f}"
    except Exception:
        return str(val)


def execute_approved_tool(
    db: Session,
    user: UserModel,
    salon: SalonModel,
    authorized_branch_id: Optional[str],
    request: ToolCallRequest,
) -> Tuple[Dict[str, Any], List[VerifiedFact]]:
    """
    Validate and execute a single allowlisted read-only tool.
    Returns (minimized_llm_payload, verified_facts).
    """
    if request.tool_name not in APPROVED_TOOLS:
        raise ToolExecutionError(
            request.tool_name,
            f"Tool '{request.tool_name}' is not in the approved read-only catalogue.",
        )

    args = request.arguments
    tname = request.tool_name
    facts: List[VerifiedFact] = []

    # ── Business Intelligence (S2-02) ───────────────────────────────────────
    if tname in (
        "get_business_overview",
        "get_sales_trends",
        "get_service_performance",
        "get_branch_performance",
    ):
        data = get_cached_or_compute_metrics(
            db=db,
            user=user,
            salon=salon,
            period_type=args.period,
            start_date=args.start_date,
            end_date=args.end_date,
            requested_branch_id=authorized_branch_id,
        )
        period_info = data["period"]
        gen_at = data["generated_at"]

        if tname == "get_business_overview":
            metrics = data["metrics"]
            for mid in ("net_collected", "gross_paid_sales", "total_refunds", "invoice_count", "average_invoice_value"):
                m = metrics.get(mid)
                if m:
                    unit = m.get("unit", "")
                    val = m.get("value", 0)
                    facts.append(
                        VerifiedFact(
                            metric_id=mid,
                            label=m.get("label", mid),
                            value=val,
                            formatted_value=_fmt_inr(val) if unit == "INR" else str(int(val) if unit == "count" else val),
                            unit=unit,
                            period=period_info,
                            source_tool=tname,
                            calculated_at=gen_at,
                        )
                    )
            return _bound_json({"period": period_info, "metrics": metrics, "data_quality": data["data_quality"]}), facts

        if tname == "get_sales_trends":
            return _bound_json({"period": period_info, "daily_trends": data["daily_trends"][-14:]}), facts

        if tname == "get_service_performance":
            return _bound_json({"period": period_info, "service_performance": data["service_performance"]}), facts

        if tname == "get_branch_performance":
            return _bound_json({"period": period_info, "branch_comparisons": data["branch_comparisons"]}), facts

    # ── Customer Intelligence (S2-03) ───────────────────────────────────────
    if tname in (
        "get_customer_segment_summary",
        "get_customer_retention_summary",
        "get_customer_activity_trends",
        "get_customer_service_trends",
    ):
        rp = resolve_reporting_period(args.period, start_date=args.start_date, end_date=args.end_date)
        data = get_cached_or_compute_customer_intelligence(
            db=db,
            user=user,
            salon=salon,
            requested_branch_id=authorized_branch_id,
            period_start=rp.start_date,
            period_end=rp.end_date,
        )
        period_info = {"type": rp.period_type.value, "start_date": rp.start_date, "end_date": rp.end_date}
        gen_at = data["generated_at"]
        ov = data["overview"]
        ret = data["retention"]

        if tname == "get_customer_segment_summary":
            facts.append(
                VerifiedFact(
                    metric_id="total_customers",
                    label="Total Customers",
                    value=ov["total_customers"],
                    formatted_value=str(ov["total_customers"]),
                    unit="count",
                    period=period_info,
                    source_tool=tname,
                    calculated_at=gen_at,
                )
            )
            return _bound_json({"period": period_info, "overview": ov}), facts

        if tname == "get_customer_retention_summary":
            facts.extend([
                VerifiedFact(
                    metric_id="at_risk_customers",
                    label="At-Risk Customers",
                    value=ret["at_risk_count"],
                    formatted_value=str(ret["at_risk_count"]),
                    unit="count",
                    period=period_info,
                    source_tool=tname,
                    calculated_at=gen_at,
                ),
                VerifiedFact(
                    metric_id="inactive_customers",
                    label="Inactive Customers",
                    value=ret["inactive_count"],
                    formatted_value=str(ret["inactive_count"]),
                    unit="count",
                    period=period_info,
                    source_tool=tname,
                    calculated_at=gen_at,
                ),
            ])
            # Minimized retention summary without PII
            return _bound_json({
                "period": period_info,
                "at_risk_count": ret["at_risk_count"],
                "inactive_count": ret["inactive_count"],
            }), facts

        if tname == "get_customer_activity_trends":
            facts.extend([
                VerifiedFact(
                    metric_id="new_customers_period",
                    label="New Customers (Period)",
                    value=ov["new_customers_period"],
                    formatted_value=str(ov["new_customers_period"]),
                    unit="count",
                    period=period_info,
                    source_tool=tname,
                    calculated_at=gen_at,
                ),
                VerifiedFact(
                    metric_id="returning_customers_period",
                    label="Returning Customers (Period)",
                    value=ov["returning_customers_period"],
                    formatted_value=str(ov["returning_customers_period"]),
                    unit="count",
                    period=period_info,
                    source_tool=tname,
                    calculated_at=gen_at,
                ),
            ])
            return _bound_json({
                "period": period_info,
                "new_customers_period": ov["new_customers_period"],
                "returning_customers_period": ov["returning_customers_period"],
            }), facts

        if tname == "get_customer_service_trends":
            return _bound_json({"period": period_info, "popular_services": data["popular_services"][:10]}), facts

    # ── Appointment Intelligence (S2-04) ────────────────────────────────────
    if tname == "get_appointment_forecast":
        fc = get_cached_or_compute_forecast(
            db=db,
            user=user,
            salon=salon,
            horizon_days=args.horizon_days,
            requested_branch_id=authorized_branch_id,
        )
        if fc.get("sufficient_data"):
            facts.append(
                VerifiedFact(
                    metric_id=f"appointment_forecast_{fc['horizon_days']}d",
                    label=f"Forecast Next {fc['horizon_days']} Days (Estimate)",
                    value=fc["predicted_total_appointments"],
                    formatted_value=f"~{fc['predicted_total_appointments']} appointments",
                    unit="appointments",
                    period={"horizon_days": fc["horizon_days"]},
                    source_tool=tname,
                    calculated_at=fc["generated_at"],
                    is_estimate=True,
                )
            )
        return _bound_json({"forecast": fc}), facts

    if tname in (
        "get_appointment_overview",
        "get_appointment_trends",
        "get_peak_hours",
        "get_cancellation_summary",
        "get_no_show_summary",
        "get_appointment_capacity_summary",
    ):
        data = get_cached_or_compute_appointment_metrics(
            db=db,
            user=user,
            salon=salon,
            period_type=args.period,
            start_date=args.start_date,
            end_date=args.end_date,
            requested_branch_id=authorized_branch_id,
        )
        period_info = data["period"]
        gen_at = data["generated_at"]
        ov = data["overview"]

        if tname == "get_appointment_overview":
            facts.extend([
                VerifiedFact(
                    metric_id="active_scheduled_demand",
                    label="Scheduled Appointments",
                    value=ov["active_scheduled_demand"],
                    formatted_value=str(ov["active_scheduled_demand"]),
                    unit="count",
                    period=period_info,
                    source_tool=tname,
                    calculated_at=gen_at,
                ),
                VerifiedFact(
                    metric_id="completed_appointments",
                    label="Completed Appointments",
                    value=ov["completed_count"],
                    formatted_value=str(ov["completed_count"]),
                    unit="count",
                    period=period_info,
                    source_tool=tname,
                    calculated_at=gen_at,
                ),
            ])
            return _bound_json({"period": period_info, "overview": ov, "branch_comparisons": data["branch_comparisons"]}), facts

        if tname == "get_appointment_trends":
            return _bound_json({
                "period": period_info,
                "weekday_demand": data["weekday_demand"],
                "service_trends": data["service_trends"][:10],
                "branch_comparisons": data["branch_comparisons"],
            }), facts

        if tname == "get_peak_hours":
            return _bound_json({
                "period": period_info,
                "peak_hours": data["peak_hours"],
                "low_demand_hours": data["low_demand_hours"],
                "weekday_demand": data["weekday_demand"],
            }), facts

        if tname == "get_cancellation_summary":
            facts.append(
                VerifiedFact(
                    metric_id="cancellation_rate_percent",
                    label="Cancellation Rate",
                    value=ov["cancellation_rate_percent"],
                    formatted_value=f"{ov['cancellation_rate_percent']}%" if ov["cancellation_rate_percent"] is not None else "N/A",
                    unit="%",
                    period=period_info,
                    source_tool=tname,
                    calculated_at=gen_at,
                )
            )
            return _bound_json({
                "period": period_info,
                "cancelled_count": ov["cancelled_count"],
                "rescheduled_count": ov["rescheduled_count"],
                "cancellation_rate_percent": ov["cancellation_rate_percent"],
            }), facts

        if tname == "get_no_show_summary":
            facts.append(
                VerifiedFact(
                    metric_id="confirmed_no_show_count",
                    label="Confirmed No-Shows",
                    value=ov["confirmed_no_show_count"],
                    formatted_value=str(ov["confirmed_no_show_count"]),
                    unit="count",
                    period=period_info,
                    source_tool=tname,
                    calculated_at=gen_at,
                )
            )
            return _bound_json({
                "period": period_info,
                "confirmed_no_show_count": ov["confirmed_no_show_count"],
                "unknown_outcome_count": ov["unknown_outcome_count"],
                "no_show_rate_percent": ov["no_show_rate_percent"],
            }), facts

        if tname == "get_appointment_capacity_summary":
            return _bound_json({"period": period_info, "capacity": data["capacity"]}), facts

    # ── Inventory Intelligence (S2-05) ──────────────────────────────────────
    if tname == "get_inventory_depletion_forecast":
        forecasts = get_cached_or_compute_inventory_forecasts(
            db=db,
            user=user,
            salon=salon,
            horizon_days=args.horizon_days,
            requested_branch_id=authorized_branch_id,
        )
        return _bound_json({"horizon_days": args.horizon_days, "forecasts": forecasts[:15]}), facts

    if tname in (
        "get_inventory_overview",
        "get_low_stock_items",
        "get_inventory_consumption",
        "get_slow_moving_products",
        "get_reorder_recommendations",
    ):
        data = get_cached_or_compute_inventory_metrics(
            db=db,
            user=user,
            salon=salon,
            period_type=args.period,
            start_date=args.start_date,
            end_date=args.end_date,
            requested_branch_id=authorized_branch_id,
        )
        period_info = data["period"]
        gen_at = data["generated_at"]
        ov = data["overview"]

        if tname == "get_inventory_overview":
            facts.extend([
                VerifiedFact(
                    metric_id="total_inventory_items",
                    label="Total Inventory Items",
                    value=ov["total_items"],
                    formatted_value=str(ov["total_items"]),
                    unit="count",
                    period=period_info,
                    source_tool=tname,
                    calculated_at=gen_at,
                ),
                VerifiedFact(
                    metric_id="out_of_stock_count",
                    label="Out of Stock Items",
                    value=ov["out_of_stock_count"],
                    formatted_value=str(ov["out_of_stock_count"]),
                    unit="count",
                    period=period_info,
                    source_tool=tname,
                    calculated_at=gen_at,
                ),
                VerifiedFact(
                    metric_id="low_stock_count",
                    label="Low / Below-Min Items",
                    value=ov["below_min_count"] + ov["low_stock_count"],
                    formatted_value=str(ov["below_min_count"] + ov["low_stock_count"]),
                    unit="count",
                    period=period_info,
                    source_tool=tname,
                    calculated_at=gen_at,
                ),
            ])
            # Exclude cost_value from LLM context to uphold S2-05 cost/supplier minimization
            safe_ov = {k: v for k, v in ov.items() if "cost" not in k}
            return _bound_json({"scope": data["scope"], "period": period_info, "overview": safe_ov}), facts

        if tname == "get_low_stock_items":
            low = [
                {
                    "item_id": i["item_id"],
                    "name": i["name"],
                    "unit": i["unit"],
                    "current_stock": i["current_stock"],
                    "min_threshold": i["min_threshold"],
                    "stock_status": i["stock_status"],
                }
                for i in data["low_stock_items"][:15]
            ]
            return _bound_json({"scope": data["scope"], "low_stock_items": low}), facts

        if tname == "get_inventory_consumption":
            return _bound_json({
                "scope": data["scope"],
                "period": period_info,
                "movement_summary": data["movement_summary"],
                "daily_consumption": data["daily_consumption"][-14:],
            }), facts

        if tname == "get_slow_moving_products":
            slow = [
                {"item_id": i["item_id"], "name": i["name"], "current_stock": i["current_stock"], "unit": i["unit"]}
                for i in data["slow_moving_items"][:15]
            ]
            return _bound_json({"scope": data["scope"], "slow_moving_items": slow}), facts

        if tname == "get_reorder_recommendations":
            return _bound_json({"scope": data["scope"], "reorder_recommendations": data["reorder_recommendations"][:15]}), facts

    raise ToolExecutionError(tname, f"Unhandled tool '{tname}'.")
