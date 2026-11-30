"""FastAPI router for S2-08 AI Automated Marketing Campaigns."""

import json
from datetime import datetime
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.api.v1.router import (
    assert_record_branch_access,
    require_salon_manager,
    resolve_authorized_branch_id,
)
from app.core.database import get_db
from app.core.models import (
    CustomerModel,
    MarketingCampaignEventModel,
    MarketingCampaignModel,
    MarketingCampaignOfferModel,
    MarketingConsentRecordModel,
    SalonModel,
    UserModel,
    WhatsAppTemplateModel,
)
from app.services.ai_marketing.analytics import (
    compute_campaign_analytics,
    compute_marketing_overview,
)
from app.services.ai_marketing.approval_service import (
    approve_campaign,
    invalidate_approval_on_edit,
)
from app.services.ai_marketing.audience_builder import build_deterministic_audience
from app.services.ai_marketing.campaign_executor import execute_campaign
from app.services.ai_marketing.consent import (
    grant_marketing_consent,
    has_explicit_marketing_consent,
    withdraw_marketing_consent,
)
from app.services.ai_marketing.content_generator import (
    generate_campaign_content,
    generate_campaign_strategy,
    validate_generated_marketing_copy,
)
from app.services.ai_marketing.frequency_controls import check_customer_frequency_cap
from app.services.ai_marketing.schemas import (
    AudienceFilterSpec,
    CampaignContentGenerateRequest,
    CampaignCreateRequest,
    CampaignOfferCreateRequest,
    CampaignScheduleRequest,
    CampaignUpdateRequest,
    ConsentUpdateRequest,
)
from app.services.ai_marketing.template_registry import validate_offer_for_campaign


ai_marketing_router = APIRouter(prefix="/api/v1/ai/marketing", tags=["AI Marketing Campaigns"])


def _get_authorized_campaign(
    db: Session,
    *,
    campaign_id: str,
    user: UserModel,
    salon_id: str,
) -> MarketingCampaignModel:
    camp = (
        db.query(MarketingCampaignModel)
        .filter(
            MarketingCampaignModel.id == campaign_id,
            MarketingCampaignModel.salon_id == salon_id,
        )
        .first()
    )
    if not camp:
        raise HTTPException(status_code=404, detail="Marketing campaign not found.")
    if camp.branch_id:
        assert_record_branch_access(user, salon_id, camp.branch_id, db)
    else:
        resolve_authorized_branch_id(user, salon_id, None, db)
    return camp


# ============================================================================
# 1. Offers & Templates
# ============================================================================

@ai_marketing_router.post("/offers")
def create_marketing_offer(
    payload: CampaignOfferCreateRequest,
    auth: tuple[UserModel, SalonModel] = Depends(require_salon_manager),
    db: Session = Depends(get_db),
):
    user, salon = auth
    branch_id = resolve_authorized_branch_id(user, salon.id, payload.branch_id, db)
    offer = MarketingCampaignOfferModel(
        salon_id=salon.id,
        branch_id=branch_id,
        name=payload.name.strip(),
        offer_type=payload.offer_type,
        discount_value=float(payload.discount_value),
        applicable_service_ids_json=json.dumps(payload.applicable_service_ids),
        valid_from=payload.valid_from,
        valid_until=payload.valid_until,
        usage_limit=payload.usage_limit,
        is_active=True,
        approved_by_user_id=user.id,
        approved_at=datetime.utcnow(),
    )
    db.add(offer)
    db.commit()
    return offer.to_dict()


@ai_marketing_router.get("/offers")
def list_marketing_offers(
    auth: tuple[UserModel, SalonModel] = Depends(require_salon_manager),
    db: Session = Depends(get_db),
):
    _user, salon = auth
    rows = (
        db.query(MarketingCampaignOfferModel)
        .filter(MarketingCampaignOfferModel.salon_id == salon.id)
        .order_by(MarketingCampaignOfferModel.created_at.desc())
        .all()
    )
    return {"offers": [r.to_dict() for r in rows]}


@ai_marketing_router.get("/templates")
def list_marketing_templates(
    auth: tuple[UserModel, SalonModel] = Depends(require_salon_manager),
    db: Session = Depends(get_db),
):
    _user, salon = auth
    rows = (
        db.query(WhatsAppTemplateModel)
        .filter(
            WhatsAppTemplateModel.tenant_id == salon.id,
            WhatsAppTemplateModel.channel_type == "SALON",
            WhatsAppTemplateModel.category == "MARKETING",
        )
        .order_by(WhatsAppTemplateModel.template_name.asc())
        .all()
    )
    return {"templates": [r.to_dict() for r in rows]}


# ============================================================================
# 2. Campaign CRUD
# ============================================================================

@ai_marketing_router.post("/campaigns")
def create_campaign(
    payload: CampaignCreateRequest,
    auth: tuple[UserModel, SalonModel] = Depends(require_salon_manager),
    db: Session = Depends(get_db),
):
    user, salon = auth
    branch_id = resolve_authorized_branch_id(user, salon.id, payload.branch_id or payload.audience_filter.branch_id, db)
    offer = validate_offer_for_campaign(db, salon_id=salon.id, offer_id=payload.offer_id, branch_id=branch_id)
    clean_body = ""
    if payload.message_body.strip():
        clean_body = validate_generated_marketing_copy(message_body=payload.message_body, offer=offer)

    spec = payload.audience_filter.model_copy(update={"branch_id": branch_id})
    camp = MarketingCampaignModel(
        salon_id=salon.id,
        branch_id=branch_id,
        created_by_user_id=user.id,
        name=payload.name.strip(),
        category=payload.category,
        objective=payload.objective.strip(),
        channel="whatsapp",
        status="DRAFT",
        audience_filter_json=json.dumps(spec.model_dump()),
        title=payload.title.strip(),
        message_body=clean_body,
        cta_text=payload.cta_text.strip(),
        language=payload.language,
        template_id=payload.template_id,
        template_params_json=json.dumps(payload.template_params),
        offer_id=payload.offer_id,
        scheduled_at=payload.scheduled_at.replace(tzinfo=None) if payload.scheduled_at and payload.scheduled_at.tzinfo else payload.scheduled_at,
        quiet_hours_start=payload.quiet_hours_start if payload.quiet_hours_start is not None else 21,
        quiet_hours_end=payload.quiet_hours_end if payload.quiet_hours_end is not None else 9,
        daily_cap_per_customer=payload.daily_cap_per_customer if payload.daily_cap_per_customer is not None else 1,
        weekly_cap_per_customer=payload.weekly_cap_per_customer if payload.weekly_cap_per_customer is not None else 2,
        monthly_cap_per_customer=payload.monthly_cap_per_customer if payload.monthly_cap_per_customer is not None else 4,
        min_interval_days=payload.min_interval_days if payload.min_interval_days is not None else 3,
    )
    db.add(camp)
    db.flush()
    db.add(
        MarketingCampaignEventModel(
            salon_id=salon.id,
            campaign_id=camp.id,
            actor_user_id=user.id,
            event_type="campaign_created",
            details_json=json.dumps({"category": camp.category}),
        )
    )
    db.commit()
    return camp.to_dict()


@ai_marketing_router.get("/campaigns")
def list_campaigns(
    branchId: Optional[str] = Query(default=None),
    auth: tuple[UserModel, SalonModel] = Depends(require_salon_manager),
    db: Session = Depends(get_db),
):
    user, salon = auth
    auth_branch = resolve_authorized_branch_id(user, salon.id, branchId, db)
    q = db.query(MarketingCampaignModel).filter(MarketingCampaignModel.salon_id == salon.id)
    if auth_branch:
        q = q.filter(MarketingCampaignModel.branch_id == auth_branch)
    rows = q.order_by(MarketingCampaignModel.created_at.desc()).limit(50).all()
    return {"campaigns": [r.to_dict() for r in rows]}


@ai_marketing_router.get("/campaigns/{campaign_id}")
def get_campaign(
    campaign_id: str,
    auth: tuple[UserModel, SalonModel] = Depends(require_salon_manager),
    db: Session = Depends(get_db),
):
    user, salon = auth
    camp = _get_authorized_campaign(db, campaign_id=campaign_id, user=user, salon_id=salon.id)
    return camp.to_dict()


@ai_marketing_router.patch("/campaigns/{campaign_id}")
def update_campaign(
    campaign_id: str,
    payload: CampaignUpdateRequest,
    auth: tuple[UserModel, SalonModel] = Depends(require_salon_manager),
    db: Session = Depends(get_db),
):
    user, salon = auth
    camp = _get_authorized_campaign(db, campaign_id=campaign_id, user=user, salon_id=salon.id)
    if camp.status in ("SENDING", "COMPLETED"):
        raise HTTPException(status_code=400, detail=f"Cannot modify campaign in state '{camp.status}'.")

    invalidate_approval_on_edit(db, campaign=camp, actor_user_id=user.id, reason="campaign_updated")

    if payload.name is not None:
        camp.name = payload.name.strip()
    if payload.objective is not None:
        camp.objective = payload.objective.strip()
    if payload.branch_id is not None:
        camp.branch_id = resolve_authorized_branch_id(user, salon.id, payload.branch_id, db)
    if payload.audience_filter is not None:
        spec = payload.audience_filter.model_copy(update={"branch_id": camp.branch_id})
        camp.audience_filter_json = json.dumps(spec.model_dump())
    if payload.title is not None:
        camp.title = payload.title.strip()
    if payload.cta_text is not None:
        camp.cta_text = payload.cta_text.strip()
    if payload.language is not None:
        camp.language = payload.language
    if payload.template_id is not None:
        camp.template_id = payload.template_id
    if payload.template_params is not None:
        camp.template_params_json = json.dumps(payload.template_params)
    if payload.offer_id is not None:
        camp.offer_id = payload.offer_id
    if payload.scheduled_at is not None:
        camp.scheduled_at = (
            payload.scheduled_at.replace(tzinfo=None)
            if payload.scheduled_at.tzinfo
            else payload.scheduled_at
        )
    if payload.quiet_hours_start is not None:
        camp.quiet_hours_start = payload.quiet_hours_start
    if payload.quiet_hours_end is not None:
        camp.quiet_hours_end = payload.quiet_hours_end
    if payload.daily_cap_per_customer is not None:
        camp.daily_cap_per_customer = payload.daily_cap_per_customer
    if payload.weekly_cap_per_customer is not None:
        camp.weekly_cap_per_customer = payload.weekly_cap_per_customer
    if payload.monthly_cap_per_customer is not None:
        camp.monthly_cap_per_customer = payload.monthly_cap_per_customer
    if payload.min_interval_days is not None:
        camp.min_interval_days = payload.min_interval_days

    offer = validate_offer_for_campaign(db, salon_id=salon.id, offer_id=camp.offer_id, branch_id=camp.branch_id)
    if payload.message_body is not None:
        camp.message_body = validate_generated_marketing_copy(message_body=payload.message_body, offer=offer)

    db.commit()
    return camp.to_dict()


@ai_marketing_router.delete("/campaigns/{campaign_id}")
def delete_campaign(
    campaign_id: str,
    auth: tuple[UserModel, SalonModel] = Depends(require_salon_manager),
    db: Session = Depends(get_db),
):
    user, salon = auth
    camp = _get_authorized_campaign(db, campaign_id=campaign_id, user=user, salon_id=salon.id)
    if camp.status == "SENDING":
        raise HTTPException(status_code=400, detail="Cannot delete a campaign while sending.")
    db.delete(camp)
    db.commit()
    return {"deleted": True, "campaignId": campaign_id}


# ============================================================================
# 3. AI Strategy, Content & Audience Preview
# ============================================================================

@ai_marketing_router.post("/campaigns/{campaign_id}/generate-strategy")
def generate_strategy_endpoint(
    campaign_id: str,
    payload: CampaignContentGenerateRequest,
    auth: tuple[UserModel, SalonModel] = Depends(require_salon_manager),
    db: Session = Depends(get_db),
):
    user, salon = auth
    camp = _get_authorized_campaign(db, campaign_id=campaign_id, user=user, salon_id=salon.id)
    res = generate_campaign_strategy(db, user=user, salon=salon, campaign=camp, prompt_text=payload.prompt)
    strat = res["strategy"]
    if strat.get("recommended_audience"):
        spec = AudienceFilterSpec.model_validate(strat["recommended_audience"]).model_copy(update={"branch_id": camp.branch_id})
        camp.audience_filter_json = json.dumps(spec.model_dump())
    invalidate_approval_on_edit(db, campaign=camp, actor_user_id=user.id, reason="strategy_regenerated")
    db.commit()
    return {"campaign": camp.to_dict(), **res}


@ai_marketing_router.post("/campaigns/{campaign_id}/preview-audience")
def preview_audience_endpoint(
    campaign_id: str,
    auth: tuple[UserModel, SalonModel] = Depends(require_salon_manager),
    db: Session = Depends(get_db),
):
    user, salon = auth
    camp = _get_authorized_campaign(db, campaign_id=campaign_id, user=user, salon_id=salon.id)
    spec = AudienceFilterSpec.model_validate(json.loads(camp.audience_filter_json or "{}"))
    aud = build_deterministic_audience(
        db,
        salon=salon,
        spec=spec,
        authorized_branch_id=camp.branch_id,
        frequency_check_fn=lambda cid: check_customer_frequency_cap(
            db,
            salon_id=salon.id,
            customer_id=cid,
            daily_cap=camp.daily_cap_per_customer,
            weekly_cap=camp.weekly_cap_per_customer,
            monthly_cap=camp.monthly_cap_per_customer,
            min_interval_days=camp.min_interval_days,
        ),
    )
    camp.audience_summary_json = json.dumps(aud["summary"])
    if camp.status == "DRAFT":
        camp.status = "AUDIENCE_READY"
    db.commit()
    return {"campaignId": camp.id, "summary": aud["summary"]}


@ai_marketing_router.get("/campaigns/{campaign_id}/audience-summary")
def get_audience_summary_endpoint(
    campaign_id: str,
    auth: tuple[UserModel, SalonModel] = Depends(require_salon_manager),
    db: Session = Depends(get_db),
):
    user, salon = auth
    camp = _get_authorized_campaign(db, campaign_id=campaign_id, user=user, salon_id=salon.id)
    return {"campaignId": camp.id, "summary": json.loads(camp.audience_summary_json or "{}")}


@ai_marketing_router.post("/campaigns/{campaign_id}/generate-content")
def generate_content_endpoint(
    campaign_id: str,
    payload: CampaignContentGenerateRequest,
    auth: tuple[UserModel, SalonModel] = Depends(require_salon_manager),
    db: Session = Depends(get_db),
):
    user, salon = auth
    camp = _get_authorized_campaign(db, campaign_id=campaign_id, user=user, salon_id=salon.id)
    offer = validate_offer_for_campaign(db, salon_id=salon.id, offer_id=camp.offer_id, branch_id=camp.branch_id)
    summary = json.loads(camp.audience_summary_json or "{}")
    res = generate_campaign_content(
        db,
        user=user,
        salon=salon,
        campaign=camp,
        audience_summary=summary,
        offer=offer,
        prompt_text=payload.prompt,
        language=payload.language,
    )
    content = res["content"]
    invalidate_approval_on_edit(db, campaign=camp, actor_user_id=user.id, reason="content_generated")
    camp.title = content.get("title", camp.title)
    camp.message_body = content.get("message_body", camp.message_body)
    camp.cta_text = content.get("cta_text", camp.cta_text)
    camp.language = payload.language
    if content.get("template_parameters"):
        camp.template_params_json = json.dumps(content["template_parameters"])
    camp.status = "CONTENT_READY"
    db.commit()
    return {"campaign": camp.to_dict(), **res}


# ============================================================================
# 4. Approval, Scheduling, Pause, Resume, Cancel
# ============================================================================

@ai_marketing_router.post("/campaigns/{campaign_id}/approve")
def approve_campaign_endpoint(
    campaign_id: str,
    auth: tuple[UserModel, SalonModel] = Depends(require_salon_manager),
    db: Session = Depends(get_db),
):
    user, salon = auth
    camp = _get_authorized_campaign(db, campaign_id=campaign_id, user=user, salon_id=salon.id)
    approve_campaign(db, campaign=camp, approver=user)
    db.commit()
    return camp.to_dict()


@ai_marketing_router.post("/campaigns/{campaign_id}/schedule")
async def schedule_campaign_endpoint(
    campaign_id: str,
    payload: CampaignScheduleRequest,
    auth: tuple[UserModel, SalonModel] = Depends(require_salon_manager),
    db: Session = Depends(get_db),
):
    user, salon = auth
    camp = _get_authorized_campaign(db, campaign_id=campaign_id, user=user, salon_id=salon.id)

    if payload.execute_now:
        if camp.status not in ("APPROVED", "SCHEDULED"):
            raise HTTPException(status_code=400, detail="Campaign must be explicitly APPROVED before scheduling or execution.")
        res = await execute_campaign(db, campaign=camp, actor_user_id=user.id, ignore_quiet_hours=False)
        return {"campaign": camp.to_dict(), "execution": res}

    if camp.status in ("SENDING", "COMPLETED", "CANCELLED"):
        raise HTTPException(status_code=400, detail=f"Cannot schedule campaign in state '{camp.status}'.")
    if not payload.scheduled_at:
        raise HTTPException(status_code=400, detail="scheduledAt is required when executeNow is false.")

    new_sched = (
        payload.scheduled_at.replace(tzinfo=None)
        if payload.scheduled_at.tzinfo
        else payload.scheduled_at
    )
    if camp.status in ("APPROVED", "SCHEDULED"):
        if camp.scheduled_at != new_sched:
            invalidate_approval_on_edit(db, campaign=camp, actor_user_id=user.id, reason="schedule_changed")
            camp.scheduled_at = new_sched
            db.commit()
            return {"campaign": camp.to_dict(), "reapprovalRequired": True}
        camp.status = "SCHEDULED"
        db.add(
            MarketingCampaignEventModel(
                salon_id=salon.id,
                campaign_id=camp.id,
                actor_user_id=user.id,
                event_type="campaign_scheduled",
                details_json=json.dumps({"scheduledAt": camp.scheduled_at.isoformat()}),
            )
        )
        db.commit()
        return {"campaign": camp.to_dict(), "reapprovalRequired": False}

    camp.scheduled_at = new_sched
    db.commit()
    return {"campaign": camp.to_dict(), "reapprovalRequired": False}


@ai_marketing_router.post("/campaigns/{campaign_id}/pause")
def pause_campaign_endpoint(
    campaign_id: str,
    auth: tuple[UserModel, SalonModel] = Depends(require_salon_manager),
    db: Session = Depends(get_db),
):
    user, salon = auth
    camp = _get_authorized_campaign(db, campaign_id=campaign_id, user=user, salon_id=salon.id)
    if camp.status not in ("SCHEDULED", "QUEUED", "SENDING"):
        raise HTTPException(status_code=400, detail=f"Cannot pause campaign in state '{camp.status}'.")
    camp.status = "PAUSED"
    db.add(
        MarketingCampaignEventModel(
            salon_id=salon.id,
            campaign_id=camp.id,
            actor_user_id=user.id,
            event_type="campaign_paused",
        )
    )
    db.commit()
    return camp.to_dict()


@ai_marketing_router.post("/campaigns/{campaign_id}/resume")
def resume_campaign_endpoint(
    campaign_id: str,
    auth: tuple[UserModel, SalonModel] = Depends(require_salon_manager),
    db: Session = Depends(get_db),
):
    user, salon = auth
    camp = _get_authorized_campaign(db, campaign_id=campaign_id, user=user, salon_id=salon.id)
    if camp.status != "PAUSED":
        raise HTTPException(status_code=400, detail="Only PAUSED campaigns can be resumed.")
    camp.status = "SCHEDULED" if camp.scheduled_at else "APPROVED"
    db.add(
        MarketingCampaignEventModel(
            salon_id=salon.id,
            campaign_id=camp.id,
            actor_user_id=user.id,
            event_type="campaign_resumed",
        )
    )
    db.commit()
    return camp.to_dict()


@ai_marketing_router.post("/campaigns/{campaign_id}/cancel")
def cancel_campaign_endpoint(
    campaign_id: str,
    auth: tuple[UserModel, SalonModel] = Depends(require_salon_manager),
    db: Session = Depends(get_db),
):
    user, salon = auth
    camp = _get_authorized_campaign(db, campaign_id=campaign_id, user=user, salon_id=salon.id)
    if camp.status in ("COMPLETED", "CANCELLED"):
        raise HTTPException(status_code=400, detail=f"Campaign is already '{camp.status}'.")
    camp.status = "CANCELLED"
    camp.approval_hash = None
    db.add(
        MarketingCampaignEventModel(
            salon_id=salon.id,
            campaign_id=camp.id,
            actor_user_id=user.id,
            event_type="campaign_cancelled",
        )
    )
    db.commit()
    return camp.to_dict()


# ============================================================================
# 5. Analytics & Consent
# ============================================================================

@ai_marketing_router.get("/campaigns/{campaign_id}/analytics")
def get_campaign_analytics_endpoint(
    campaign_id: str,
    auth: tuple[UserModel, SalonModel] = Depends(require_salon_manager),
    db: Session = Depends(get_db),
):
    user, salon = auth
    camp = _get_authorized_campaign(db, campaign_id=campaign_id, user=user, salon_id=salon.id)
    res = compute_campaign_analytics(db, campaign=camp)
    db.commit()
    return res


@ai_marketing_router.get("/analytics/overview")
def get_marketing_overview_endpoint(
    branchId: Optional[str] = Query(default=None),
    auth: tuple[UserModel, SalonModel] = Depends(require_salon_manager),
    db: Session = Depends(get_db),
):
    user, salon = auth
    auth_branch = resolve_authorized_branch_id(user, salon.id, branchId, db)
    return compute_marketing_overview(db, salon_id=salon.id, branch_id=auth_branch)


@ai_marketing_router.get("/customers/{customer_id}/consent")
def get_customer_consent_endpoint(
    customer_id: str,
    auth: tuple[UserModel, SalonModel] = Depends(require_salon_manager),
    db: Session = Depends(get_db),
):
    user, salon = auth
    cust = db.query(CustomerModel).filter(CustomerModel.id == customer_id, CustomerModel.salon_id == salon.id).first()
    if not cust:
        raise HTTPException(status_code=404, detail="Customer not found.")
    if cust.branch_id:
        assert_record_branch_access(user, salon.id, cust.branch_id, db)

    records = (
        db.query(MarketingConsentRecordModel)
        .filter(MarketingConsentRecordModel.salon_id == salon.id, MarketingConsentRecordModel.customer_id == cust.id)
        .all()
    )
    return {
        "customerId": cust.id,
        "whatsappMarketingEligible": has_explicit_marketing_consent(db, salon_id=salon.id, customer_id=cust.id),
        "records": [r.to_dict() for r in records],
    }


@ai_marketing_router.post("/customers/{customer_id}/opt-in")
def opt_in_customer_endpoint(
    customer_id: str,
    payload: ConsentUpdateRequest,
    auth: tuple[UserModel, SalonModel] = Depends(require_salon_manager),
    db: Session = Depends(get_db),
):
    user, salon = auth
    cust = db.query(CustomerModel).filter(CustomerModel.id == customer_id, CustomerModel.salon_id == salon.id).first()
    if not cust:
        raise HTTPException(status_code=404, detail="Customer not found.")
    if cust.branch_id:
        assert_record_branch_access(user, salon.id, cust.branch_id, db)

    rec = grant_marketing_consent(
        db,
        salon_id=salon.id,
        customer_id=cust.id,
        channel=payload.channel,
        consent_category=payload.consent_category,
        consent_source=payload.consent_source,
        evidence_ref=payload.evidence_ref,
        actor_user_id=user.id,
    )
    db.commit()
    return rec.to_dict()


@ai_marketing_router.post("/customers/{customer_id}/opt-out")
def opt_out_customer_endpoint(
    customer_id: str,
    auth: tuple[UserModel, SalonModel] = Depends(require_salon_manager),
    db: Session = Depends(get_db),
):
    user, salon = auth
    cust = db.query(CustomerModel).filter(CustomerModel.id == customer_id, CustomerModel.salon_id == salon.id).first()
    if not cust:
        raise HTTPException(status_code=404, detail="Customer not found.")
    if cust.branch_id:
        assert_record_branch_access(user, salon.id, cust.branch_id, db)

    cancelled = withdraw_marketing_consent(
        db,
        salon_id=salon.id,
        customer_id=cust.id,
        reason="staff_recorded_opt_out",
        actor_user_id=user.id,
    )
    db.commit()
    return {"customerId": cust.id, "optedOut": True, "cancelledPendingSends": cancelled}
