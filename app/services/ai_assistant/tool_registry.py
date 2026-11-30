"""Strict allowlisted read-only tool catalogue for S2-06 AI Assistant."""

from dataclasses import dataclass
from typing import Dict, Tuple


@dataclass(frozen=True)
class ToolDefinition:
    tool_name: str
    domain: str
    description: str
    data_source: str
    read_only: bool = True


APPROVED_TOOLS: Dict[str, ToolDefinition] = {
    # ── Business Intelligence (S2-02) ───────────────────────────────────────
    "get_business_overview": ToolDefinition(
        tool_name="get_business_overview",
        domain="business",
        description="Net collected revenue, gross paid sales, refunds, paid invoice count, and average invoice value.",
        data_source="S2-02 Business Insights",
    ),
    "get_sales_trends": ToolDefinition(
        tool_name="get_sales_trends",
        domain="business",
        description="Daily sales, refund, and booking trends for the reporting period.",
        data_source="S2-02 Business Insights",
    ),
    "get_service_performance": ToolDefinition(
        tool_name="get_service_performance",
        domain="business",
        description="Top and declining services by sales amount and quantity sold.",
        data_source="S2-02 Business Insights",
    ),
    "get_branch_performance": ToolDefinition(
        tool_name="get_branch_performance",
        domain="business",
        description="Authorized branch-wise sales and booking comparisons.",
        data_source="S2-02 Business Insights",
    ),
    # ── Customer Intelligence (S2-03) ───────────────────────────────────────
    "get_customer_segment_summary": ToolDefinition(
        tool_name="get_customer_segment_summary",
        domain="customers",
        description="Anonymised customer segment counts (loyal, high_value, regular, new, at_risk, inactive, walk_in).",
        data_source="S2-03 Customer Intelligence",
    ),
    "get_customer_retention_summary": ToolDefinition(
        tool_name="get_customer_retention_summary",
        domain="customers",
        description="Counts and pseudonymous risk summaries for at-risk and inactive customers (no PII).",
        data_source="S2-03 Customer Intelligence",
    ),
    "get_customer_activity_trends": ToolDefinition(
        tool_name="get_customer_activity_trends",
        domain="customers",
        description="New vs returning visiting customer counts.",
        data_source="S2-03 Customer Intelligence",
    ),
    "get_customer_service_trends": ToolDefinition(
        tool_name="get_customer_service_trends",
        domain="customers",
        description="Popular services ranked by bookings and unique customers.",
        data_source="S2-03 Customer Intelligence",
    ),
    # ── Appointment Intelligence (S2-04) ────────────────────────────────────
    "get_appointment_overview": ToolDefinition(
        tool_name="get_appointment_overview",
        domain="appointments",
        description="Scheduled, created, completed, pending, cancelled, rescheduled, and future booked counts.",
        data_source="S2-04 Appointment Intelligence",
    ),
    "get_appointment_trends": ToolDefinition(
        tool_name="get_appointment_trends",
        domain="appointments",
        description="Daily, weekday, and service-level appointment booking trends.",
        data_source="S2-04 Appointment Intelligence",
    ),
    "get_peak_hours": ToolDefinition(
        tool_name="get_peak_hours",
        domain="appointments",
        description="Peak booking hours, low-demand windows, and busiest weekdays.",
        data_source="S2-04 Appointment Intelligence",
    ),
    "get_cancellation_summary": ToolDefinition(
        tool_name="get_cancellation_summary",
        domain="appointments",
        description="Cancellation counts, cancellation rate, and rescheduled count.",
        data_source="S2-04 Appointment Intelligence",
    ),
    "get_no_show_summary": ToolDefinition(
        tool_name="get_no_show_summary",
        domain="appointments",
        description="Confirmed no-show count/rate separately from unknown past outcomes.",
        data_source="S2-04 Appointment Intelligence",
    ),
    "get_appointment_forecast": ToolDefinition(
        tool_name="get_appointment_forecast",
        domain="appointments",
        description="Deterministic appointment demand forecast for 7, 14, or 30 days with sufficiency and backtest MAE.",
        data_source="S2-04 Appointment Intelligence",
    ),
    "get_appointment_capacity_summary": ToolDefinition(
        tool_name="get_appointment_capacity_summary",
        domain="appointments",
        description="Chair-window reference capacity, staff workload, overlap conflicts, and shift-data limitations.",
        data_source="S2-04 Appointment Intelligence",
    ),
    # ── Inventory Intelligence (S2-05) ──────────────────────────────────────
    "get_inventory_overview": ToolDefinition(
        tool_name="get_inventory_overview",
        domain="inventory",
        description="Salon-wide inventory item counts, units by unit, low/out-of-stock/overstock/slow-moving counts.",
        data_source="S2-05 Inventory Intelligence",
    ),
    "get_low_stock_items": ToolDefinition(
        tool_name="get_low_stock_items",
        domain="inventory",
        description="Out-of-stock, below-minimum, and low-stock products (no supplier or cost secrets).",
        data_source="S2-05 Inventory Intelligence",
    ),
    "get_inventory_consumption": ToolDefinition(
        tool_name="get_inventory_consumption",
        domain="inventory",
        description="Ledger-verified daily product consumption and movement category breakdown.",
        data_source="S2-05 Inventory Intelligence",
    ),
    "get_slow_moving_products": ToolDefinition(
        tool_name="get_slow_moving_products",
        domain="inventory",
        description="Slow-moving products (excluding newly added insufficient-history items).",
        data_source="S2-05 Inventory Intelligence",
    ),
    "get_inventory_depletion_forecast": ToolDefinition(
        tool_name="get_inventory_depletion_forecast",
        domain="inventory",
        description="Deterministic product depletion projections and estimated stockout dates (7/14/30d).",
        data_source="S2-05 Inventory Intelligence",
    ),
    "get_reorder_recommendations": ToolDefinition(
        tool_name="get_reorder_recommendations",
        domain="inventory",
        description="Estimated reorder review suggestions with explicit missing lead-time/safety-stock assumptions.",
        data_source="S2-05 Inventory Intelligence",
    ),
}


def get_tool_catalogue_summary() -> Tuple[Dict[str, str], ...]:
    return tuple(
        {
            "tool_name": t.tool_name,
            "domain": t.domain,
            "description": t.description,
            "data_source": t.data_source,
        }
        for t in APPROVED_TOOLS.values()
    )
