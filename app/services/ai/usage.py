"""Database-backed AI usage accounting, atomic quota enforcement, and security audit logging."""

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
import uuid
from sqlalchemy import func, text
from sqlalchemy.orm import Session

from app.core.models import AIAuditLogModel, AIUsageRecordModel, SalonModel
from app.services.ai.config import AISettings
from app.services.ai.schemas import AIErrorCode, AIProviderError


def _utc_day_start() -> datetime:
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def calculate_estimated_cost(
    settings: AISettings,
    provider: str,
    model: str,
    input_tokens: int,
    output_tokens: int,
) -> Tuple[Optional[float], bool]:
    """
    Calculates cost strictly from configured pricing metadata.
    Never invents token prices; returns (None, False) when pricing is unknown.
    """
    pricing = settings.lookup_pricing(provider, model)
    if pricing is None:
        return None, False
    cost = (max(0, input_tokens) / 1000.0) * pricing.input_per_1k + (
        max(0, output_tokens) / 1000.0
    ) * pricing.output_per_1k
    return round(cost, 6), True


def record_ai_audit_event(
    db: Session,
    event_type: str,
    outcome: str,
    tenant_id: Optional[str] = None,
    user_id: Optional[str] = None,
    feature: Optional[str] = None,
    provider: Optional[str] = None,
    model: Optional[str] = None,
    detail_code: Optional[str] = None,
) -> None:
    """Writes a secret-free, prompt-free security audit event."""
    entry = AIAuditLogModel(
        id=f"aia_{uuid.uuid4().hex[:12]}",
        tenant_id=tenant_id,
        user_id=user_id,
        feature=feature,
        event_type=event_type,
        provider=provider,
        model=model,
        outcome=outcome,
        detail_code=detail_code,
        created_at=datetime.now(timezone.utc).replace(tzinfo=None),
    )
    db.add(entry)
    db.commit()


def reserve_ai_quota_slot(
    db: Session,
    settings: AISettings,
    tenant_id: str,
    user_id: str,
    branch_id: Optional[str],
    feature: str,
    prompt_id: str,
    prompt_version: str,
) -> str:
    """
    Atomically checks daily request and budget quotas and reserves an IN_FLIGHT usage row.
    Uses row-level locking on the tenant salon row in PostgreSQL (and transactional serialization
    in SQLite) so concurrent requests cannot bypass per-user/per-tenant/global limits.
    """
    day_start = _utc_day_start()
    dialect_name = db.bind.dialect.name if db.bind is not None else "sqlite"

    if dialect_name == "postgresql":
        db.query(SalonModel).filter(SalonModel.id == tenant_id).with_for_update().first()
    else:
        # Force an immediate write lock in SQLite before reading counters
        db.execute(
            text("UPDATE salons SET name = name WHERE id = :tid"),
            {"tid": tenant_id},
        )

    tenant_req_count = (
        db.query(func.count(AIUsageRecordModel.id))
        .filter(
            AIUsageRecordModel.tenant_id == tenant_id,
            AIUsageRecordModel.created_at >= day_start,
        )
        .scalar()
        or 0
    )
    if tenant_req_count >= settings.max_requests_per_tenant:
        db.rollback()
        record_ai_audit_event(
            db,
            event_type="quota_exceeded",
            outcome="denied",
            tenant_id=tenant_id,
            user_id=user_id,
            feature=feature,
            detail_code="TENANT_REQUEST_LIMIT",
        )
        raise AIProviderError(
            code=AIErrorCode.QUOTA_EXCEEDED,
            message="Daily tenant AI request limit reached.",
            http_status=429,
        )

    user_req_count = (
        db.query(func.count(AIUsageRecordModel.id))
        .filter(
            AIUsageRecordModel.tenant_id == tenant_id,
            AIUsageRecordModel.user_id == user_id,
            AIUsageRecordModel.created_at >= day_start,
        )
        .scalar()
        or 0
    )
    if user_req_count >= settings.max_requests_per_user:
        db.rollback()
        record_ai_audit_event(
            db,
            event_type="quota_exceeded",
            outcome="denied",
            tenant_id=tenant_id,
            user_id=user_id,
            feature=feature,
            detail_code="USER_REQUEST_LIMIT",
        )
        raise AIProviderError(
            code=AIErrorCode.QUOTA_EXCEEDED,
            message="Daily user AI request limit reached.",
            http_status=429,
        )

    global_req_count = (
        db.query(func.count(AIUsageRecordModel.id))
        .filter(AIUsageRecordModel.created_at >= day_start)
        .scalar()
        or 0
    )
    if global_req_count >= settings.max_global_requests:
        db.rollback()
        record_ai_audit_event(
            db,
            event_type="quota_exceeded",
            outcome="denied",
            tenant_id=tenant_id,
            user_id=user_id,
            feature=feature,
            detail_code="GLOBAL_REQUEST_LIMIT",
        )
        raise AIProviderError(
            code=AIErrorCode.QUOTA_EXCEEDED,
            message="Daily global AI request limit reached.",
            http_status=429,
        )

    if settings.daily_tenant_budget > 0:
        tenant_spend = float(
            db.query(func.coalesce(func.sum(AIUsageRecordModel.estimated_cost), 0.0))
            .filter(
                AIUsageRecordModel.tenant_id == tenant_id,
                AIUsageRecordModel.created_at >= day_start,
            )
            .scalar()
            or 0.0
        )
        if tenant_spend >= settings.daily_tenant_budget:
            db.rollback()
            record_ai_audit_event(
                db,
                event_type="quota_exceeded",
                outcome="denied",
                tenant_id=tenant_id,
                user_id=user_id,
                feature=feature,
                detail_code="TENANT_BUDGET_LIMIT",
            )
            raise AIProviderError(
                code=AIErrorCode.QUOTA_EXCEEDED,
                message="Daily tenant AI budget reached.",
                http_status=429,
            )

    if settings.daily_global_budget > 0:
        global_spend = float(
            db.query(func.coalesce(func.sum(AIUsageRecordModel.estimated_cost), 0.0))
            .filter(AIUsageRecordModel.created_at >= day_start)
            .scalar()
            or 0.0
        )
        if global_spend >= settings.daily_global_budget:
            db.rollback()
            record_ai_audit_event(
                db,
                event_type="quota_exceeded",
                outcome="denied",
                tenant_id=tenant_id,
                user_id=user_id,
                feature=feature,
                detail_code="GLOBAL_BUDGET_LIMIT",
            )
            raise AIProviderError(
                code=AIErrorCode.QUOTA_EXCEEDED,
                message="Daily global AI budget reached.",
                http_status=429,
            )

    usage_id = f"aiu_{uuid.uuid4().hex[:12]}"
    rec = AIUsageRecordModel(
        id=usage_id,
        tenant_id=tenant_id,
        user_id=user_id,
        branch_id=branch_id,
        feature=feature,
        prompt_id=prompt_id,
        prompt_version=prompt_version,
        provider="",
        model="",
        input_tokens=0,
        output_tokens=0,
        estimated_cost=None,
        pricing_known=False,
        duration_ms=0,
        success=False,
        failure_category="IN_FLIGHT",
        created_at=datetime.now(timezone.utc).replace(tzinfo=None),
    )
    db.add(rec)
    db.commit()
    return usage_id


def finalize_ai_usage_slot(
    db: Session,
    usage_id: str,
    provider: str,
    model: str,
    input_tokens: int,
    output_tokens: int,
    estimated_cost: Optional[float],
    pricing_known: bool,
    duration_ms: int,
    success: bool,
    failure_category: Optional[str] = None,
) -> None:
    """Updates a reserved AI usage record with final execution metrics."""
    rec = db.query(AIUsageRecordModel).filter(AIUsageRecordModel.id == usage_id).first()
    if not rec:
        return
    rec.provider = provider
    rec.model = model
    rec.input_tokens = max(0, int(input_tokens))
    rec.output_tokens = max(0, int(output_tokens))
    rec.estimated_cost = estimated_cost
    rec.pricing_known = pricing_known
    rec.duration_ms = max(0, int(duration_ms))
    rec.success = success
    rec.failure_category = failure_category
    db.commit()


def get_tenant_usage_records(
    db: Session,
    tenant_id: str,
    branch_id: Optional[str] = None,
    feature: Optional[str] = None,
    limit: int = 100,
) -> List[Dict[str, Any]]:
    q = db.query(AIUsageRecordModel).filter(AIUsageRecordModel.tenant_id == tenant_id)
    if branch_id:
        q = q.filter(AIUsageRecordModel.branch_id == branch_id)
    if feature:
        q = q.filter(AIUsageRecordModel.feature == feature)
    rows = q.order_by(AIUsageRecordModel.created_at.desc()).limit(max(1, min(limit, 500))).all()
    return [r.to_dict() for r in rows]


def get_tenant_usage_summary(
    db: Session,
    tenant_id: str,
    branch_id: Optional[str] = None,
) -> Dict[str, Any]:
    q = db.query(AIUsageRecordModel).filter(AIUsageRecordModel.tenant_id == tenant_id)
    if branch_id:
        q = q.filter(AIUsageRecordModel.branch_id == branch_id)
    rows = q.all()
    total_requests = len(rows)
    succeeded = sum(1 for r in rows if r.success)
    failed = total_requests - succeeded
    input_tokens = sum(int(r.input_tokens or 0) for r in rows)
    output_tokens = sum(int(r.output_tokens or 0) for r in rows)
    known_costs = [float(r.estimated_cost) for r in rows if r.pricing_known and r.estimated_cost is not None]
    unknown_pricing_requests = sum(1 for r in rows if not r.pricing_known)
    return {
        "tenantId": tenant_id,
        "branchId": branch_id,
        "totalRequests": total_requests,
        "succeededRequests": succeeded,
        "failedRequests": failed,
        "inputTokens": input_tokens,
        "outputTokens": output_tokens,
        "totalTokens": input_tokens + output_tokens,
        "knownEstimatedCostUsd": round(sum(known_costs), 6) if known_costs else None,
        "unknownPricingRequests": unknown_pricing_requests,
    }
