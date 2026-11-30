"""Strict Pydantic schemas for S2-05 AI Inventory Intelligence."""

from typing import Dict, List, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field


class InventoryOverview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope: Literal["salon_wide"] = "salon_wide"
    branch_stock_supported: Literal[False] = False
    scope_note: str = (
        "Physical inventory (InventoryModel) is salon-wide in RUVEXI; branch-level physical stock locations are not modeled."
    )
    total_items: int = Field(ge=0)
    units_by_unit: Dict[str, int] = Field(default_factory=dict)
    out_of_stock_count: int = Field(ge=0)
    below_min_count: int = Field(ge=0)
    low_stock_count: int = Field(ge=0)
    normal_stock_count: int = Field(ge=0)
    overstock_count: int = Field(ge=0)
    slow_moving_count: int = Field(ge=0)
    insufficient_history_count: int = Field(ge=0)
    estimated_cost_value_inr: Optional[float] = None
    cost_value_complete: bool = False


class ProductStockIntelligenceItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_id: str
    sku: str
    name: str
    category: str
    unit: str
    current_stock: int
    min_threshold: int
    threshold_source: Literal["configured", "estimated_default"] = "configured"
    stock_status: Literal["out_of_stock", "below_min", "low_stock", "normal", "overstock"]
    slow_moving_status: Literal["active", "slow_moving", "insufficient_history"]
    total_restocked: int = Field(ge=0)
    total_sold: int = Field(ge=0)
    total_service_consumed: int = Field(ge=0)
    total_refund_restocked: int = Field(ge=0)
    total_damaged: int = Field(ge=0)
    total_adjustments: int = 0
    net_consumption_units: int = Field(ge=0)
    avg_daily_consumption: float = Field(ge=0.0)
    days_since_last_movement: Optional[int] = None
    estimated_days_until_stockout: Optional[float] = None
    last_restocked: Optional[str] = None
    data_complete: bool = True


class DailyConsumptionPoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    date: str
    units_consumed: int = Field(ge=0)
    units_restocked: int = Field(ge=0)
    units_refund_restocked: int = Field(ge=0)
    units_damaged: int = Field(ge=0)


class MovementSummaryByCategory(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: str
    total_qty_delta: int
    event_count: int = Field(ge=0)
    treated_as_consumption: bool


class ReorderRecommendationItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_id: str
    sku: str
    name: str
    unit: str
    current_stock: int
    min_threshold: int
    avg_daily_consumption: float = Field(ge=0.0)
    suggested_reorder_qty: Optional[int] = Field(default=None, ge=0)
    urgency: Literal["critical", "high", "medium", "low"]
    is_estimate: Literal[True] = True
    missing_assumptions: List[str] = Field(default_factory=list)
    rationale: str


class BacktestSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    executed: bool = False
    training_days: int = Field(ge=0)
    evaluation_days: int = Field(ge=0)
    mae: Optional[float] = None
    wape_percent: Optional[float] = None
    bias: Optional[float] = None
    flat_baseline_mae: Optional[float] = None
    outperforms_flat_baseline: Optional[bool] = None
    notes: str = ""


class ProductDepletionForecast(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_id: str
    sku: str
    name: str
    unit: str
    horizon_days: int = Field(ge=1, le=30)
    status: Literal["available", "insufficient_data"]
    sufficient_data: bool
    current_stock: int
    avg_daily_consumption: float = Field(ge=0.0)
    projected_consumption: Optional[float] = None
    projected_ending_stock: Optional[float] = None
    estimated_days_until_stockout: Optional[float] = None
    estimated_stockout_date: Optional[str] = None
    method_id: str
    method_version: str
    history_days_covered: int = Field(ge=0)
    consumption_events_count: int = Field(ge=0)
    backtest: BacktestSummary
    warnings: List[str] = Field(default_factory=list)
    generated_at: str


class InventoryDataQualityInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    is_complete: bool = True
    warnings: List[str] = Field(default_factory=list)


class InventoryAIObservation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(..., min_length=1, max_length=600)
    sentiment: Literal["positive", "attention", "neutral"] = "neutral"
    metric_ids: List[str] = Field(default_factory=list, max_length=5)


class InventoryAIRecommendation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: str = Field(..., min_length=1, max_length=500)
    rationale: str = Field(..., min_length=1, max_length=600)
    priority: Literal["high", "medium", "low"] = "medium"
    metric_ids: List[str] = Field(default_factory=list, max_length=5)


class InventoryIntelligenceAIOutput(BaseModel):
    """Strict validated AI output for Inventory Intelligence. No PII, cost, or supplier secrets."""

    model_config = ConfigDict(extra="forbid")

    executive_summary: str = Field(..., min_length=1, max_length=1500)
    stock_risk_summary: str = Field(..., min_length=1, max_length=700)
    depletion_summary: str = Field(..., min_length=1, max_length=700)
    observations: List[InventoryAIObservation] = Field(default_factory=list, max_length=8)
    recommendations: List[InventoryAIRecommendation] = Field(default_factory=list, max_length=6)
    evidence_strength: Literal["strong", "moderate", "limited"] = "moderate"
    is_ai_generated: Literal[True] = True
    disclaimer: str = Field(
        default="AI-generated advisory commentary; all stock quantities, consumption rates, and depletion estimates come from RUVEXI backend records.",
        max_length=400,
    )
