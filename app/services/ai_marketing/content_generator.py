"""AI strategy & content generation with strict PII minimization and offer validation for S2-08."""

import html
import re
from typing import Any, Dict, Optional
from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core.models import (
    MarketingCampaignModel,
    MarketingCampaignOfferModel,
    SalonModel,
    ServiceModel,
    UserModel,
)
from app.services.ai.orchestrator import AIOrchestrator
from app.services.ai.schemas import AIFeature, AIProviderError
from app.services.ai.security import minimize_payload_for_ai, sanitize_untrusted_text
from app.services.ai_marketing.schemas import (
    AudienceFilterSpec,
    MarketingContentAIOutput,
    MarketingStrategyAIOutput,
)


_DISCOUNT_CLAIM_RE = re.compile(r"\b(\d{1,3}\s*%\s*off|flat\s*[₹$]?\s*\d+|free\s+\w+|discount\s+of\s+\d+)\b", re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def validate_generated_marketing_copy(
    *,
    message_body: str,
    offer: Optional[MarketingCampaignOfferModel],
) -> str:
    """Sanitizes HTML and blocks unsupported discount claims when no active offer is attached."""
    clean = _HTML_TAG_RE.sub("", message_body or "").strip()
    clean = html.unescape(clean)
    if not clean:
        raise HTTPException(status_code=400, detail="Generated campaign content cannot be empty.")

    if _DISCOUNT_CLAIM_RE.search(clean) and offer is None:
        raise HTTPException(
            status_code=400,
            detail="Unsupported discount claim detected without an active backend-approved offer.",
        )
    if offer is not None and offer.offer_type == "percentage_discount":
        pct_matches = re.findall(r"(\d{1,3})\s*%", clean)
        for m in pct_matches:
            if float(m) != float(offer.discount_value):
                raise HTTPException(
                    status_code=400,
                    detail=f"Campaign copy mentions {m}%, which contradicts approved offer ({offer.discount_value}%).",
                )
    return clean[:1024]


def generate_campaign_strategy(
    db: Session,
    *,
    user: UserModel,
    salon: SalonModel,
    campaign: MarketingCampaignModel,
    prompt_text: str,
    orchestrator: Optional[AIOrchestrator] = None,
) -> Dict[str, Any]:
    orch = orchestrator or AIOrchestrator()
    services = [
        {"name": s.name, "category": s.category, "price": float(s.price or 0.0)}
        for s in db.query(ServiceModel).filter(ServiceModel.salon_id == salon.id, ServiceModel.is_active == True).limit(15).all()
    ]
    ctx = minimize_payload_for_ai({
        "salon_name": salon.name,
        "campaign_category": campaign.category,
        "services": services,
        "branch_id": campaign.branch_id,
    })
    clean_prompt = sanitize_untrusted_text(prompt_text or campaign.objective or campaign.name, max_len=600)

    try:
        res = orch.generate(
            db=db,
            user=user,
            salon=salon,
            feature=AIFeature.MARKETING,
            user_prompt=clean_prompt,
            context=ctx,
            requested_branch_id=campaign.branch_id,
            output_schema_override=MarketingStrategyAIOutput,
            prompt_id_override="marketing.campaign_strategy",
        )
        return {"aiStatus": "success", "provider": res.provider, "strategy": res.output}
    except AIProviderError:
        # Deterministic fallback based on category/prompt
        days_match = re.search(r"\b(\d{2,3})\s*days?\b", clean_prompt.lower())
        days = int(days_match.group(1)) if days_match else 60
        spec = AudienceFilterSpec(
            segment="inactive" if campaign.category == "reengagement" else None,
            last_visit_operator="greater_than_or_equal" if campaign.category == "reengagement" else None,
            last_visit_days=days if campaign.category == "reengagement" else None,
            branch_id=campaign.branch_id,
        )
        return {
            "aiStatus": "fallback",
            "provider": None,
            "strategy": {
                "recommended_category": campaign.category,
                "campaign_objective": clean_prompt or f"{campaign.category} campaign for {salon.name}",
                "recommended_audience": spec.model_dump(),
                "rationale": f"Deterministic strategy targeting consented {salon.name} customers.",
            },
        }


def generate_campaign_content(
    db: Session,
    *,
    user: UserModel,
    salon: SalonModel,
    campaign: MarketingCampaignModel,
    audience_summary: Dict[str, Any],
    offer: Optional[MarketingCampaignOfferModel],
    prompt_text: str = "",
    language: str = "en_US",
    orchestrator: Optional[AIOrchestrator] = None,
) -> Dict[str, Any]:
    orch = orchestrator or AIOrchestrator()
    # Anonymized aggregate context ONLY — never send customer names, phones, or emails
    ctx = minimize_payload_for_ai({
        "salon_name": salon.name,
        "category": campaign.category,
        "language": language,
        "eligible_count": audience_summary.get("eligibleCount", 0),
        "branch_distribution": audience_summary.get("branchDistribution", {}),
        "approved_offer": {
            "name": offer.name,
            "offer_type": offer.offer_type,
            "discount_value": offer.discount_value,
        } if offer else None,
    })
    clean_prompt = sanitize_untrusted_text(
        prompt_text or campaign.objective or f"Create {campaign.category} campaign copy", max_len=600
    )

    try:
        res = orch.generate(
            db=db,
            user=user,
            salon=salon,
            feature=AIFeature.MARKETING,
            user_prompt=clean_prompt,
            context=ctx,
            requested_branch_id=campaign.branch_id,
            output_schema_override=MarketingContentAIOutput,
            prompt_id_override="marketing.copy_generation",
        )
        out = dict(res.output)
        out["message_body"] = validate_generated_marketing_copy(
            message_body=out.get("message_body", ""),
            offer=offer,
        )
        return {"aiStatus": "success", "provider": res.provider, "content": out}
    except AIProviderError:
        offer_line = (
            f" Enjoy our {offer.name} ({offer.discount_value:g}% off)."
            if offer and offer.offer_type == "percentage_discount"
            else (f" Enjoy our {offer.name}." if offer else "")
        )
        body = f"Hi {{1}}, we miss seeing you at {salon.name}!{offer_line} Reply to book your next visit or reply STOP to opt out."
        return {
            "aiStatus": "fallback",
            "provider": None,
            "content": {
                "title": f"{salon.name} — {campaign.name}",
                "message_body": validate_generated_marketing_copy(message_body=body, offer=offer),
                "cta_text": "Book Now",
                "short_variant": f"Visit {salon.name} soon!{offer_line}",
                "template_parameters": [],
            },
        }
