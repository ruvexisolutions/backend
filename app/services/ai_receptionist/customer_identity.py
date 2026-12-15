"""Canonical E.164 phone normalization, ambiguity-safe matching, and trusted OTP verification for S2-07."""

import re
import secrets
from datetime import datetime, timedelta
from typing import Optional, Tuple
from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.core.models import (
    AIReceptionistConversationModel,
    CustomerModel,
    OTPModel,
    SalonModel,
)
from app.core.security import check_rate_limit, hash_password, verify_password


# Supported international country calling codes and their valid national subscriber digit lengths
_COUNTRY_RULES = {
    "1": (10, 10),     # US / CA
    "44": (10, 10),    # UK
    "61": (9, 9),      # AU
    "65": (8, 8),      # SG
    "91": (10, 10),    # IN
    "971": (9, 9),     # AE
}


def _salon_supports_india_default(salon: Optional[SalonModel]) -> bool:
    if salon is None:
        return False
    currency = (salon.currency or "").strip().upper()
    salon_phone = (salon.phone or "").strip()
    if currency in ("INR", "₹", "RS"):
        return True
    if salon_phone.startswith("+91"):
        return True
    return False


def normalize_phone_e164(
    phone: Optional[str],
    salon: Optional[SalonModel] = None,
) -> Optional[str]:
    """
    Normalizes a phone number into canonical E.164 (+<cc><national_number>).
    Returns None for invalid, incomplete, unsupported, or ambiguous numbers.
    """
    raw = (phone or "").strip()
    if not raw:
        return None
    if re.search(r"[A-Za-z]", raw):
        return None

    cleaned = re.sub(r"[\s().\-]", "", raw)
    if cleaned.startswith("00"):
        cleaned = "+" + cleaned[2:]

    if cleaned.startswith("+"):
        digits = cleaned[1:]
        if not digits.isdigit() or not (8 <= len(digits) <= 15):
            return None
        for cc in sorted(_COUNTRY_RULES.keys(), key=len, reverse=True):
            if digits.startswith(cc):
                national = digits[len(cc):]
                min_len, max_len = _COUNTRY_RULES[cc]
                if not (min_len <= len(national) <= max_len):
                    return None
                if cc == "91" and national[0] not in "6789":
                    return None
                if cc == "1" and national[0] in "01":
                    return None
                return f"+{cc}{national}"
        # Unsupported country code
        return None

    # No explicit '+' prefix
    if not cleaned.isdigit():
        return None

    if _salon_supports_india_default(salon):
        if len(cleaned) == 12 and cleaned.startswith("91") and cleaned[2] in "6789":
            return f"+{cleaned}"
        if len(cleaned) == 11 and cleaned.startswith("0") and cleaned[1] in "6789":
            return f"+91{cleaned[1:]}"
        if len(cleaned) == 10 and cleaned[0] in "6789":
            return f"+91{cleaned}"
        return None

    # Non-Indian or unknown salon country context: reject bare national numbers without country code
    return None


def match_salon_customer_by_phone(
    db: Session,
    salon: SalonModel,
    phone: Optional[str],
) -> Tuple[Optional[CustomerModel], bool]:
    """
    Resolves a unique salon customer by exact canonical E.164 phone match.
    Returns (customer, is_ambiguous).
    Never picks an arbitrary customer when multiple records share the canonical number.
    """
    canonical = normalize_phone_e164(phone, salon=salon)
    if not canonical:
        return None, False

    candidates = (
        db.query(CustomerModel)
        .filter(CustomerModel.salon_id == salon.id)
        .all()
    )
    matches = [
        c for c in candidates
        if normalize_phone_e164(c.phone, salon=salon) == canonical
    ]
    if len(matches) > 1:
        return None, True
    if len(matches) == 1:
        return matches[0], False
    return None, False


def set_trusted_identity(
    conv: AIReceptionistConversationModel,
    *,
    customer: CustomerModel,
    method: str,
    verified_phone: Optional[str] = None,
    ttl_hours: int = 24,
) -> None:
    now = datetime.utcnow()
    conv.customer_id = customer.id
    conv.customer_name = customer.name
    conv.identity_verified = True
    conv.verified_method = method
    conv.verified_at = now
    conv.verification_expires_at = now + timedelta(hours=ttl_hours)
    if verified_phone:
        conv.verified_phone = verified_phone


def is_conversation_identity_trusted(
    conv: AIReceptionistConversationModel,
    salon_id: str,
) -> bool:
    """Backend-only check ensuring identity was cryptographically/OTP verified and not expired."""
    if conv.salon_id != salon_id:
        return False
    if not conv.identity_verified or not conv.customer_id or not conv.verified_method:
        return False
    if not conv.verified_at or not conv.verification_expires_at:
        return False
    if conv.verification_expires_at <= datetime.utcnow():
        return False
    return True


def get_or_create_customer_for_booking(
    db: Session,
    *,
    salon: SalonModel,
    branch_id: Optional[str],
    name: str,
    phone: str,
    allow_create: bool = True,
) -> Optional[CustomerModel]:
    from app.core.customer_filters import is_team_member_contact

    canonical = normalize_phone_e164(phone, salon=salon)
    if not canonical:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A valid phone number (E.164 or local format matching salon country) is required to confirm a booking.",
        )

    existing, is_ambiguous = match_salon_customer_by_phone(db, salon, canonical)
    if is_ambiguous:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Multiple customer profiles match this phone number. Connecting you with salon staff.",
        )
    if existing:
        if is_team_member_contact(
            db,
            salon.id,
            name=existing.name or name,
            phone=existing.phone or canonical,
            email=existing.email,
            notes=existing.notes,
        ):
            return None
        if name and not existing.name:
            existing.name = name.strip()[:120]
        return existing

    if is_team_member_contact(db, salon.id, name=name, phone=canonical):
        return None

    if not allow_create:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Customer creation is disabled for this salon.",
        )

    cust = CustomerModel(
        salon_id=salon.id,
        branch_id=branch_id or "Flagship",
        name=(name or "Salon Guest").strip()[:120],
        phone=canonical,
        whatsapp_opt_in=True,
        created_at=datetime.utcnow().isoformat(),
    )
    db.add(cust)
    db.flush()
    return cust


def request_webchat_identity_otp(
    db: Session,
    *,
    salon: SalonModel,
    conv: AIReceptionistConversationModel,
    email: str,
) -> dict:
    clean_email = (email or "").strip().lower()
    if "@" not in clean_email:
        raise HTTPException(status_code=400, detail="Valid email address is required.")

    if not check_rate_limit("rcp_otp_req", f"{salon.id}:{conv.id}:{clean_email}", 3, 300):
        raise HTTPException(status_code=429, detail="Too many OTP requests. Please wait a few minutes.")

    customer = (
        db.query(CustomerModel)
        .filter(CustomerModel.salon_id == salon.id, CustomerModel.email == clean_email)
        .first()
    )
    if not customer:
        return {"status": "sent", "message": "If an account matches this email, a verification code has been sent."}

    # Invalidate any prior unused OTPs for this (salon, conversation, email)
    target = f"rcp:{salon.id}:{conv.id}:{clean_email}"
    db.query(OTPModel).filter(OTPModel.email == target, OTPModel.is_used == False).update(
        {"is_used": True}, synchronize_session=False
    )

    otp_code = f"{secrets.randbelow(1000000):06d}"
    otp_rec = OTPModel(
        email=target,
        otp_hash=hash_password(otp_code),
        attempts=0,
        expires_at=datetime.utcnow() + timedelta(minutes=5),
    )
    db.add(otp_rec)
    db.flush()

    try:
        from app.services.email_service import send_otp_email
        send_otp_email(clean_email, "Salon Guest", otp_code)
    except Exception:
        pass

    return {"status": "sent", "message": "If an account matches this email, a verification code has been sent."}


def verify_webchat_identity_otp(
    db: Session,
    *,
    salon: SalonModel,
    conv: AIReceptionistConversationModel,
    email: str,
    otp: str,
) -> CustomerModel:
    clean_email = (email or "").strip().lower()
    target = f"rcp:{salon.id}:{conv.id}:{clean_email}"
    rec = (
        db.query(OTPModel)
        .filter(OTPModel.email == target, OTPModel.is_used == False)
        .order_by(OTPModel.created_at.desc())
        .first()
    )
    if not rec or rec.expires_at < datetime.utcnow():
        raise HTTPException(status_code=400, detail="Invalid or expired verification code.")
    if rec.attempts >= 5:
        raise HTTPException(status_code=429, detail="Too many failed verification attempts.")

    if not verify_password((otp or "").strip(), rec.otp_hash):
        rec.attempts += 1
        db.commit()
        raise HTTPException(status_code=400, detail="Invalid verification code.")

    # Atomic one-time consumption to prevent concurrent replay
    consumed = (
        db.query(OTPModel)
        .filter(OTPModel.id == rec.id, OTPModel.is_used == False)
        .update({"is_used": True}, synchronize_session=False)
    )
    if consumed != 1:
        raise HTTPException(status_code=400, detail="Verification code has already been used.")

    customer = (
        db.query(CustomerModel)
        .filter(CustomerModel.salon_id == salon.id, CustomerModel.email == clean_email)
        .first()
    )
    if not customer:
        raise HTTPException(status_code=404, detail="Customer record not found.")

    set_trusted_identity(
        conv,
        customer=customer,
        method="webchat_otp",
        verified_phone=normalize_phone_e164(customer.phone, salon=salon),
    )
    db.flush()
    return customer
