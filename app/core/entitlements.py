"""Centralized Combined SaaS Packages (Web + Mobile App) & Entitlements Matrix.

Single source of truth for plan pricing, limits, feature flags, add-ons, overrides,
and full-access accounts across Backend, Website, and Mobile App.
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from typing import Any, Dict, List, Optional

from app.core.config import is_subscription_gating_enabled

# Accounts guaranteed full Enterprise access even when subscription gating is enabled.
FULL_ACCESS_DEFAULT_EMAILS = ("outlookgood9@gmail.com",)

PLAN_ORDER: tuple[str, ...] = ("starter", "growth", "enterprise")

# Legacy / alias plan identifiers normalized to canonical package IDs.
PLAN_ALIASES: Dict[str, str] = {
    "starter": "starter",
    "basic": "starter",
    "growth": "growth",
    "pro": "growth",
    "professional": "growth",
    "enterprise": "enterprise",
    "multi_branch": "enterprise",
    "multi-branch": "enterprise",
    "chain": "enterprise",
    "free_trial": "growth",
    "trial": "growth",
}

ALL_FEATURES: tuple[str, ...] = (
    "pos_billing",
    "staff_self_billing",
    "receptionist_billing",
    "dual_billing_modes",
    "appointments",
    "customers_crm",
    "inventory_alerts",
    "public_booking_link",
    "basic_reports",
    "full_reports_expenses",
    "memberships_loyalty",
    "bill_editing",
    "payroll_commissions",
    "staff_geofence",
    "whatsapp_automation",
    "ai_suite",
    "multi_branch_consolidation",
    "style_studio",
    "custom_domain",
)

FEATURE_LABELS: Dict[str, str] = {
    "pos_billing": "POS Billing (Pending & Tips)",
    "staff_self_billing": "Staff Self-Billing Mode",
    "receptionist_billing": "Receptionist Front-Desk Billing",
    "dual_billing_modes": "Switchable Receptionist & Staff Billing",
    "appointments": "Appointments & Walk-In Queue",
    "customers_crm": "Customer CRM & Edit Details",
    "inventory_alerts": "Salon & Homecare Stock (30% Alerts)",
    "public_booking_link": "Public Online Booking Link",
    "basic_reports": "Basic Daily Reports",
    "full_reports_expenses": "Full Analytics, Reports & Expenses",
    "memberships_loyalty": "Memberships & Loyalty Cards",
    "bill_editing": "Bill Editing & Audit Trail",
    "payroll_commissions": "Payroll & Split Commissions",
    "staff_geofence": "GPS Geofenced Check-In & Live Presence",
    "whatsapp_automation": "Meta WhatsApp Cloud API & Campaigns",
    "ai_suite": "AI Suite (Assistant, Insights, Marketing & Receptionist)",
    "multi_branch_consolidation": "Multi-Branch Consolidation & Loyalty Sync",
    "style_studio": "AI Style Studio Virtual Try-On",
    "custom_domain": "Custom Domain & White-Label Booking",
}

_STARTER_FEATURES = {
    "pos_billing": True,
    "staff_self_billing": True,
    "receptionist_billing": False,
    "dual_billing_modes": False,
    "appointments": True,
    "customers_crm": True,
    "inventory_alerts": True,
    "public_booking_link": True,
    "basic_reports": True,
    "full_reports_expenses": False,
    "memberships_loyalty": False,
    "bill_editing": False,
    "payroll_commissions": False,
    "staff_geofence": False,
    "whatsapp_automation": False,
    "ai_suite": False,
    "multi_branch_consolidation": False,
    "style_studio": False,
    "custom_domain": False,
}

_GROWTH_FEATURES = {
    **_STARTER_FEATURES,
    "receptionist_billing": True,
    "dual_billing_modes": True,
    "full_reports_expenses": True,
    "memberships_loyalty": True,
    "bill_editing": True,
    "payroll_commissions": True,
    "staff_geofence": True,
    "whatsapp_automation": True,
    "ai_suite": True,
}

_ENTERPRISE_FEATURES = {key: True for key in ALL_FEATURES}

PLANS: Dict[str, Dict[str, Any]] = {
    "starter": {
        "id": "starter",
        "name": "Starter Studio",
        "shortName": "Starter",
        "badge": "Web + App",
        "tagline": "For solo studios & teams up to 3 chairs using staff self-billing.",
        "monthlyPriceInr": 1799.0,
        "annualMonthlyPriceInr": 1499.0,
        "annualDiscountPercent": 17,
        "platforms": {"web": True, "mobileApp": True},
        "limits": {
            "maxBranches": 1,
            "maxChairs": 3,
            "maxStaff": 6,
        },
        "features": _STARTER_FEATURES,
        "highlights": [
            "Combined Web Dashboard + Mobile App",
            "Up to 1 branch, 3 chairs & 6 staff",
            "Staff Self-Billing & POS (Pending + Tips)",
            "Appointments, Customer CRM & Edit Details",
            "Salon & Homecare Stock (30% Low-Stock Alerts)",
            "Public Online Booking Link & Basic Reports",
        ],
    },
    "growth": {
        "id": "growth",
        "name": "Growth Studio",
        "shortName": "Growth",
        "badge": "Most Popular",
        "tagline": "AI-powered Web + App suite with dual billing, geofence & WhatsApp.",
        "monthlyPriceInr": 5999.0,
        "annualMonthlyPriceInr": 4799.0,
        "annualDiscountPercent": 20,
        "platforms": {"web": True, "mobileApp": True},
        "limits": {
            "maxBranches": 2,
            "maxChairs": 10,
            "maxStaff": 20,
        },
        "features": _GROWTH_FEATURES,
        "highlights": [
            "Everything in Starter (Web + Mobile App)",
            "Up to 2 branches, 10 chairs & 20 staff",
            "Receptionist & Staff Dual Billing Mode",
            "AI Suite (Assistant, Insights, Marketing & Receptionist)",
            "GPS Geofenced Check-In & Live Staff Presence",
            "Memberships, Loyalty Cards, Bill Editing & Payroll",
            "Meta WhatsApp Cloud API & Campaigns",
        ],
    },
    "enterprise": {
        "id": "enterprise",
        "name": "Multi-Branch Chain",
        "shortName": "Enterprise",
        "badge": "Unlimited",
        "tagline": "Unlimited outlets, AI Style Studio, cross-branch loyalty & white-label.",
        "monthlyPriceInr": 12999.0,
        "annualMonthlyPriceInr": 10399.0,
        "annualDiscountPercent": 20,
        "platforms": {"web": True, "mobileApp": True},
        "limits": {
            "maxBranches": None,
            "maxChairs": None,
            "maxStaff": None,
        },
        "features": _ENTERPRISE_FEATURES,
        "highlights": [
            "Everything in Growth (Web + Mobile App)",
            "Unlimited branches, chairs & staff",
            "Multi-Branch Consolidation & Cross-Branch Loyalty",
            "AI Style Studio Virtual Try-On",
            "Custom Domain & White-Label Booking",
            "Priority Concierge & Dedicated SLA",
        ],
    },
}

# Optional per-salon add-on bundles toggleable via Admin console.
ADDONS: Dict[str, Dict[str, Any]] = {
    "ai_suite": {
        "id": "ai_suite",
        "name": "AI Suite Add-On",
        "monthlyPriceInr": 999.0,
        "features": ["ai_suite"],
    },
    "whatsapp_automation": {
        "id": "whatsapp_automation",
        "name": "WhatsApp Automation Add-On",
        "monthlyPriceInr": 799.0,
        "features": ["whatsapp_automation"],
    },
    "staff_geofence": {
        "id": "staff_geofence",
        "name": "GPS Geofence & Presence Add-On",
        "monthlyPriceInr": 499.0,
        "features": ["staff_geofence"],
    },
    "dual_billing": {
        "id": "dual_billing",
        "name": "Receptionist & Staff Dual Billing Add-On",
        "monthlyPriceInr": 499.0,
        "features": ["receptionist_billing", "dual_billing_modes"],
    },
    "style_studio": {
        "id": "style_studio",
        "name": "AI Style Studio Try-On Add-On",
        "monthlyPriceInr": 1499.0,
        "features": ["style_studio"],
    },
}

PLAN_PRICES_MONTHLY_INR: Dict[str, float] = {
    "starter": 1799.0,
    "growth": 5999.0,
    "pro": 5999.0,  # legacy alias mapped to growth
    "enterprise": 12999.0,
}

PLAN_PRICES_ANNUAL_MONTHLY_INR: Dict[str, float] = {
    "starter": 1499.0,
    "growth": 4799.0,
    "pro": 4799.0,
    "enterprise": 10399.0,
}


def normalize_plan_id(raw_plan: Optional[str], *, allow_trial: bool = False) -> str:
    """Maps raw/legacy plan names to canonical plan IDs ('starter' | 'growth' | 'enterprise')."""
    val = str(raw_plan or "").strip().lower()
    if allow_trial and val in ("", "free_trial", "trial"):
        return "free_trial"
    return PLAN_ALIASES.get(val, "growth")


def get_full_access_emails() -> set[str]:
    """Returns lowercased emails granted unconditional full Enterprise access."""
    raw_env = os.getenv("FULL_ACCESS_EMAILS") or ""
    emails = {e.strip().lower() for e in raw_env.split(",") if e.strip()}
    emails.update(FULL_ACCESS_DEFAULT_EMAILS)
    return emails


def is_full_access_email(email: Optional[str]) -> bool:
    if not email:
        return False
    return str(email).strip().lower() in get_full_access_emails()


def has_full_access_override(salon: Any = None, user: Any = None) -> bool:
    """True if the caller or workspace owner email has unconditional full Enterprise access."""
    if user is not None and is_full_access_email(getattr(user, "email", None)):
        return True
    if salon is not None and is_full_access_email(getattr(salon, "email", None)):
        return True
    return False


def get_required_plan_for_feature(feature_key: str) -> str:
    for pid in PLAN_ORDER:
        if PLANS[pid]["features"].get(feature_key):
            return pid
    return "enterprise"


def get_plan_price_inr(plan: str, billing_cycle: str = "monthly") -> float:
    canonical = normalize_plan_id(plan)
    cycle = str(billing_cycle or "monthly").strip().lower()
    if cycle in ("annual", "yearly"):
        # Charged annually (12x discounted monthly rate)
        return float(PLANS[canonical]["annualMonthlyPriceInr"]) * 12.0
    return float(PLANS[canonical]["monthlyPriceInr"])


def _safe_json_list(raw: Optional[str]) -> List[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return [str(item).strip() for item in parsed if str(item).strip()]
    except Exception:
        pass
    return []


def _safe_json_dict(raw: Optional[str]) -> Dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass
    return {}


def get_public_plans_catalog() -> Dict[str, Any]:
    """Serializable catalog served by GET /api/v1/subscription/plans for Web & App."""
    return {
        "currency": "INR",
        "model": "combined_web_and_app",
        "trialDays": 7,
        "trialPreviewPlan": "growth",
        "plans": [
            {
                **PLANS[pid],
                "limits": dict(PLANS[pid]["limits"]),
                "platforms": dict(PLANS[pid]["platforms"]),
                "features": dict(PLANS[pid]["features"]),
                "highlights": list(PLANS[pid]["highlights"]),
            }
            for pid in PLAN_ORDER
        ],
        "addons": [dict(ADDONS[aid]) for aid in ADDONS],
        "featureLabels": dict(FEATURE_LABELS),
    }


def resolve_salon_entitlements(
    salon: Any,
    user: Any = None,
    *,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Resolves effective combined-package entitlements for a salon + optional caller."""
    current = now or datetime.utcnow()
    gating_enabled = is_subscription_gating_enabled()
    override = has_full_access_override(salon=salon, user=user)

    raw_status = str(getattr(salon, "subscription_status", "trial") or "trial").strip().lower()
    raw_plan = str(getattr(salon, "subscription_plan", "free_trial") or "free_trial").strip().lower()
    addons = _safe_json_list(getattr(salon, "addons_json", None))
    feature_overrides = _safe_json_dict(getattr(salon, "feature_overrides_json", None))

    # Full-access override always receives full Enterprise package (even when gating is ON).
    if override:
        return {
            "plan": "enterprise",
            "storedPlan": raw_plan,
            "planName": PLANS["enterprise"]["name"],
            "effectiveStatus": "active",
            "isTrialPreview": False,
            "fullAccessOverride": True,
            "gatingEnabled": gating_enabled,
            "platforms": {"web": True, "mobileApp": True},
            "limits": {"maxBranches": None, "maxChairs": None, "maxStaff": None},
            "features": {key: True for key in ALL_FEATURES},
            "addons": addons,
            "featureOverrides": feature_overrides,
        }

    # Suspended salons stay blocked unless full-access override applied above.
    if raw_status == "suspended":
        return {
            "plan": normalize_plan_id(raw_plan),
            "storedPlan": raw_plan,
            "planName": PLANS[normalize_plan_id(raw_plan)]["name"],
            "effectiveStatus": "suspended",
            "isTrialPreview": False,
            "fullAccessOverride": False,
            "gatingEnabled": gating_enabled,
            "platforms": {"web": True, "mobileApp": True},
            "limits": dict(PLANS[normalize_plan_id(raw_plan)]["limits"]),
            "features": {key: False for key in ALL_FEATURES},
            "addons": addons,
            "featureOverrides": feature_overrides,
        }

    # When gating is bypassed globally, return full Enterprise-level access so no flows lock.
    if not gating_enabled:
        canonical = normalize_plan_id(raw_plan)
        return {
            "plan": canonical,
            "storedPlan": raw_plan,
            "planName": PLANS[canonical]["name"],
            "effectiveStatus": "active",
            "isTrialPreview": raw_status == "trial",
            "fullAccessOverride": False,
            "gatingEnabled": False,
            "platforms": {"web": True, "mobileApp": True},
            "limits": {"maxBranches": None, "maxChairs": None, "maxStaff": None},
            "features": {key: True for key in ALL_FEATURES},
            "addons": addons,
            "featureOverrides": feature_overrides,
        }

    # Gating ENABLED: evaluate active paid plan vs active trial preview vs expired.
    is_trial_preview = False
    if raw_status == "active":
        canonical = normalize_plan_id(raw_plan)
        effective_status = "active"
    elif raw_status == "trial":
        trial_ok = bool(salon.is_trial_active(now=current)) if hasattr(salon, "is_trial_active") else False
        if trial_ok:
            canonical = "growth"  # Active 7-day trial previews Growth Studio (AI + Dual Billing + Geofence)
            effective_status = "trial"
            is_trial_preview = True
        else:
            canonical = normalize_plan_id(raw_plan)
            effective_status = "expired"
    else:
        canonical = normalize_plan_id(raw_plan)
        effective_status = "expired"

    base_plan = PLANS[canonical]
    features = (
        {key: False for key in ALL_FEATURES}
        if effective_status == "expired"
        else dict(base_plan["features"])
    )
    limits = dict(base_plan["limits"])

    if effective_status != "expired":
        for addon_id in addons:
            addon = ADDONS.get(addon_id)
            if addon:
                for fk in addon["features"]:
                    features[fk] = True
        for fk, val in feature_overrides.items():
            if fk in features and isinstance(val, bool):
                features[fk] = val

    return {
        "plan": canonical,
        "storedPlan": raw_plan,
        "planName": base_plan["name"],
        "effectiveStatus": effective_status,
        "isTrialPreview": is_trial_preview,
        "fullAccessOverride": False,
        "gatingEnabled": True,
        "platforms": dict(base_plan["platforms"]),
        "limits": limits,
        "features": features,
        "addons": addons,
        "featureOverrides": feature_overrides,
    }


def is_feature_enabled(
    salon: Any,
    feature_key: str,
    user: Any = None,
    *,
    now: Optional[datetime] = None,
) -> bool:
    ent = resolve_salon_entitlements(salon, user=user, now=now)
    return bool(ent["features"].get(feature_key, False))


def get_feature_locked_payload(
    salon: Any,
    feature_key: str,
    user: Any = None,
    *,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    ent = resolve_salon_entitlements(salon, user=user, now=now)
    req_plan = get_required_plan_for_feature(feature_key)
    label = FEATURE_LABELS.get(feature_key, feature_key)
    return {
        "code": "FEATURE_LOCKED",
        "feature": feature_key,
        "featureLabel": label,
        "currentPlan": ent["plan"],
        "requiredPlan": req_plan,
        "requiredPlanName": PLANS[req_plan]["name"],
        "detail": (
            f"{label} is not included in your {ent['planName']} plan. "
            f"Upgrade to {PLANS[req_plan]['name']} (Web + Mobile App) to unlock it."
        ),
    }


def enforce_feature_or_403(
    salon: Any,
    feature_key: str,
    user: Any = None,
    *,
    now: Optional[datetime] = None,
) -> None:
    """Raises HTTP 403 with structured FEATURE_LOCKED payload when gated off."""
    from fastapi import HTTPException, status

    if not is_feature_enabled(salon, feature_key, user=user, now=now):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=get_feature_locked_payload(salon, feature_key, user=user, now=now),
        )


def enforce_plan_limit_or_403(
    salon: Any,
    user: Any,
    resource: str,
    current_count: int,
    *,
    now: Optional[datetime] = None,
) -> None:
    """Enforces numeric plan limits (maxBranches, maxStaff, maxChairs) when gating is enabled."""
    from fastapi import HTTPException, status

    ent = resolve_salon_entitlements(salon, user=user, now=now)
    if not ent["gatingEnabled"] or ent["fullAccessOverride"]:
        return
    limit_val = ent["limits"].get(resource)
    if limit_val is None:
        return
    if current_count >= int(limit_val):
        next_plan = "growth" if ent["plan"] == "starter" else "enterprise"
        resource_label = {
            "maxBranches": "branches",
            "maxStaff": "staff members",
            "maxChairs": "styling chairs",
        }.get(resource, resource)
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "LIMIT_REACHED",
                "resource": resource,
                "currentCount": current_count,
                "limit": int(limit_val),
                "currentPlan": ent["plan"],
                "requiredPlan": next_plan,
                "requiredPlanName": PLANS[next_plan]["name"],
                "detail": (
                    f"Your {ent['planName']} plan allows up to {int(limit_val)} {resource_label}. "
                    f"Upgrade to {PLANS[next_plan]['name']} (Web + Mobile App) to add more."
                ),
            },
        )
