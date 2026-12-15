"""Authoritative availability calculation, staff schedule checks, and transactional booking/reschedule/cancel for S2-07."""

import json
import re
import uuid
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple
from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core.models import (
    AIReceptionistActionAuditModel,
    AIReceptionistConversationModel,
    AIReceptionistSettingsModel,
    AppointmentModel,
    BranchModel,
    SalonModel,
    ServiceModel,
    StaffModel,
    UserModel,
)
from app.services.ai_receptionist.config import DEFAULT_CLOSE_TIME, DEFAULT_OPEN_TIME
from app.services.ai_receptionist.customer_identity import (
    get_or_create_customer_for_booking,
    is_conversation_identity_trusted,
)
from app.services.ai_receptionist.schemas import BookingState


ACTIVE_APPT_STATUSES = {"confirmed", "in_service", "scheduled"}
UNAVAILABLE_STAFF_STATUSES = {"on_leave", "day_off", "off_duty", "break", "inactive"}


def _to_minutes(hhmm: str) -> int:
    parts = (hhmm or "00:00").strip().split(":")
    return int(parts[0]) * 60 + int(parts[1])


def _from_minutes(mins: int) -> str:
    return f"{mins // 60:02d}:{mins % 60:02d}"


def _parse_12h_token(token: str) -> Optional[int]:
    m = re.match(r"^\s*(\d{1,2})(?::(\d{2}))?\s*(AM|PM)?\s*$", token, re.IGNORECASE)
    if not m:
        return None
    hr = int(m.group(1))
    mn = int(m.group(2) or 0)
    ampm = (m.group(3) or "").upper()
    if ampm == "PM" and hr != 12:
        hr += 12
    elif ampm == "AM" and hr == 12:
        hr = 0
    if not (0 <= hr <= 23 and 0 <= mn <= 59):
        return None
    return hr * 60 + mn


def _parse_salon_timing(timing_str: Optional[str], target_date: date) -> Tuple[int, int, bool]:
    """
    Parses SalonModel.timing (e.g. '10:00 AM - 09:00 PM (All Days)' or 'Closed Sundays').
    Returns (open_mins, close_mins, is_closed_on_date).
    """
    raw = (timing_str or "").strip()
    low = raw.lower()
    if low == "closed" or "closed daily" in low:
        return 0, 0, True

    day_names = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
    target_day = day_names[target_date.weekday()]
    if f"closed {target_day}" in low or f"closed on {target_day}" in low:
        return 0, 0, True

    m = re.search(
        r"(\d{1,2}(?::\d{2})?\s*(?:AM|PM)?)\s*[-–to]+\s*(\d{1,2}(?::\d{2})?\s*(?:AM|PM)?)",
        raw,
        re.IGNORECASE,
    )
    if m:
        o = _parse_12h_token(m.group(1))
        c = _parse_12h_token(m.group(2))
        if o is not None and c is not None and c > o:
            return o, c, False

    return _to_minutes(DEFAULT_OPEN_TIME), _to_minutes(DEFAULT_CLOSE_TIME), False


def _salon_local_now(salon: SalonModel) -> datetime:
    currency = (salon.currency or "").strip().upper()
    if currency in ("INR", "₹", "RS") or (salon.phone or "").strip().startswith("+91"):
        return datetime.utcnow() + timedelta(hours=5, minutes=30)
    return datetime.utcnow()


def _is_staff_eligible_for_service(staff_obj: Any, service: ServiceModel) -> bool:
    if isinstance(staff_obj, StaffModel):
        if (staff_obj.status or "").strip().lower() in UNAVAILABLE_STAFF_STATUSES:
            return False
        raw_specs = (staff_obj.specialties_json or "").strip()
        if raw_specs:
            try:
                specs = json.loads(raw_specs)
            except Exception:
                specs = []
            if isinstance(specs, list) and specs:
                norm_specs = [str(x).strip().lower() for x in specs if str(x).strip()]
                if norm_specs and not any(g in norm_specs for g in ("all", "general", "stylist")):
                    svc_cat = (service.category or "").strip().lower()
                    svc_name = (service.name or "").strip().lower()
                    if not any(
                        sp in svc_cat or svc_cat in sp or sp in svc_name or svc_name in sp
                        or (svc_cat and any(w in sp for w in svc_cat.split()))
                        for sp in norm_specs
                    ):
                        return False
    return True


def _resolve_branch_scope(db: Session, salon_id: str, branch_id: Optional[str]) -> Optional[BranchModel]:
    if not branch_id:
        return None
    branch = (
        db.query(BranchModel)
        .filter(BranchModel.id == branch_id, BranchModel.salon_id == salon_id)
        .first()
    )
    if not branch:
        raise HTTPException(status_code=404, detail="Selected branch not found for this salon.")
    if branch.is_active is False:
        raise HTTPException(status_code=400, detail="Selected branch is currently closed/inactive.")
    return branch


def compute_available_slots(
    db: Session,
    *,
    salon: SalonModel,
    service: ServiceModel,
    date_str: str,
    branch_id: Optional[str] = None,
    staff_id: Optional[str] = None,
    time_window: Optional[str] = None,
    exclude_appointment_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    Computes real available slots respecting:
    - SalonModel.timing (hours & closed days) and branch is_active/chairs capacity
    - StaffModel active status, branch assignment, leave/day_off/break status, and specialties eligibility
    - Service duration_minutes + buffer_minutes
    - Existing active AppointmentModel overlaps
    - Salon timezone (IST +05:30 for INR/+91 salons, UTC otherwise)
    """
    try:
        target_date = datetime.strptime(date_str, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid date format. Expected YYYY-MM-DD.")

    branch = _resolve_branch_scope(db, salon.id, branch_id)
    open_mins, close_mins, is_closed = _parse_salon_timing(salon.timing, target_date)
    if is_closed:
        return []

    chairs_cap = branch.chairs if branch else (salon.chairs or 8)
    if chairs_cap <= 0:
        return []

    if time_window == "morning":
        open_mins = max(open_mins, 9 * 60)
        close_mins = min(close_mins, 12 * 60)
    elif time_window == "afternoon":
        open_mins = max(open_mins, 12 * 60)
        close_mins = min(close_mins, 17 * 60)
    elif time_window == "evening":
        open_mins = max(open_mins, 17 * 60)
        close_mins = min(close_mins, 21 * 60)

    duration = int(service.duration_minutes or 45)
    buffer_mins = int(service.buffer_minutes or 5)
    step = 30

    # Prefer authoritative StaffModel roster; fall back to UserModel(role='STAFF') only if StaffModel has 0 rows for salon
    all_salon_staff = db.query(StaffModel).filter(StaffModel.salon_id == salon.id).all()
    if all_salon_staff:
        candidate_staff: List[Any] = [
            st for st in all_salon_staff
            if st.is_active
            and (not branch_id or st.branch_id in (branch_id, None, ""))
            and (not staff_id or st.id == staff_id)
            and _is_staff_eligible_for_service(st, service)
        ]
    else:
        uq = db.query(UserModel).filter(
            UserModel.salon_id == salon.id,
            UserModel.is_active == True,
            UserModel.role.in_(["STAFF", "STYLIST"]),
        )
        if branch_id:
            uq = uq.filter((UserModel.branch_id == branch_id) | (UserModel.branch_id == None))
        if staff_id:
            uq = uq.filter(UserModel.id == staff_id)
        candidate_staff = uq.all()

    if not candidate_staff:
        return []

    appts_q = db.query(AppointmentModel).filter(
        AppointmentModel.salon_id == salon.id,
        AppointmentModel.date == date_str,
    )
    if branch_id:
        appts_q = appts_q.filter(AppointmentModel.branch_id == branch_id)
    active_appts = [
        a for a in appts_q.all()
        if a.id != exclude_appointment_id and (a.status or "").lower() in ACTIVE_APPT_STATUSES
    ]

    now_local = _salon_local_now(salon)
    today_date = now_local.date()
    now_mins = now_local.hour * 60 + now_local.minute

    slots: List[Dict[str, Any]] = []
    cur = open_mins
    while cur + duration <= close_mins:
        if target_date < today_date:
            cur += step
            continue
        if target_date == today_date and cur <= now_mins + 15:
            cur += step
            continue

        slot_end = cur + duration
        slot_end_buf = slot_end + buffer_mins

        chair_conflicts = 0
        for a in active_appts:
            a_start = _to_minutes(a.start_time or a.time or "00:00")
            a_end = _to_minutes(a.end_time) if a.end_time else (a_start + int(a.duration_minutes or 45))
            if cur < a_end and slot_end_buf > a_start:
                chair_conflicts += 1

        if chair_conflicts >= chairs_cap:
            cur += step
            continue

        free_staff = None
        for st in candidate_staff:
            busy = False
            for a in active_appts:
                if a.staff_id != st.id:
                    continue
                a_start = _to_minutes(a.start_time or a.time or "00:00")
                a_end = _to_minutes(a.end_time) if a.end_time else (a_start + int(a.duration_minutes or 45))
                if cur < a_end and slot_end_buf > a_start:
                    busy = True
                    break
            if not busy:
                free_staff = st
                break

        if free_staff is None:
            cur += step
            continue

        slots.append({
            "date": date_str,
            "startTime": _from_minutes(cur),
            "endTime": _from_minutes(slot_end),
            "staffId": free_staff.id,
            "staffName": free_staff.name,
        })
        cur += step

    return slots


def create_confirmed_appointment(
    db: Session,
    *,
    salon: SalonModel,
    conv: AIReceptionistConversationModel,
    settings: AIReceptionistSettingsModel,
    service_id: str,
    date_str: str,
    start_time: str,
    customer_name: str,
    customer_phone: str,
    branch_id: Optional[str] = None,
    staff_id: Optional[str] = None,
    idempotency_key: str,
) -> Dict[str, Any]:
    """Transactionally revalidates service, branch, staff, capacity, availability & price, and creates AppointmentModel."""
    existing_audit = (
        db.query(AIReceptionistActionAuditModel)
        .filter(AIReceptionistActionAuditModel.idempotency_key == idempotency_key)
        .first()
    )
    if existing_audit and existing_audit.status == "succeeded":
        return json.loads(existing_audit.details_json or "{}")

    service = (
        db.query(ServiceModel)
        .filter(
            ServiceModel.id == service_id,
            ServiceModel.salon_id == salon.id,
            ServiceModel.is_active == True,
        )
        .first()
    )
    if not service:
        raise HTTPException(status_code=404, detail="Selected service is unavailable.")

    target_branch_id = branch_id or conv.branch_id or "Flagship"
    if branch_id:
        _resolve_branch_scope(db, salon.id, branch_id)

    try:
        db.query(SalonModel).filter(SalonModel.id == salon.id).with_for_update().first()
    except Exception:
        pass

    slots = compute_available_slots(
        db,
        salon=salon,
        service=service,
        date_str=date_str,
        branch_id=branch_id or conv.branch_id,
        staff_id=staff_id,
    )
    matched = next((s for s in slots if s["startTime"] == start_time), None)
    if not matched:
        conv.state = BookingState.BOOKING_FAILED.value
        db.flush()
        raise HTTPException(status_code=409, detail="Requested time slot is no longer available.")

    customer = get_or_create_customer_for_booking(
        db,
        salon=salon,
        branch_id=target_branch_id,
        name=customer_name,
        phone=customer_phone,
        allow_create=settings.auto_create_customer,
    )
    resolved_customer_id = customer.id if customer else "cst_walkin"
    resolved_customer_name = customer.name if customer else (customer_name or "Salon Guest")
    resolved_customer_phone = customer.phone if customer else customer_phone
    conv.customer_id = customer.id if customer else None
    conv.customer_name = resolved_customer_name

    appt = AppointmentModel(
        id=f"apt_{uuid.uuid4().hex[:12]}",
        salon_id=salon.id,
        branch_id=target_branch_id,
        customer_id=resolved_customer_id,
        customer_name=resolved_customer_name,
        customer_phone=resolved_customer_phone,
        staff_id=matched["staffId"],
        staff_name=matched["staffName"],
        service_id=service.id,
        service_name=service.name,
        date=date_str,
        start_time=matched["startTime"],
        end_time=matched["endTime"],
        time=matched["startTime"],
        duration_minutes=int(service.duration_minutes or 45),
        price=float(service.price or 0.0),
        status="confirmed",
        source=conv.channel,
        notes=f"Booked via AI Receptionist ({conv.channel})",
        created_at=datetime.utcnow().isoformat(),
    )
    db.add(appt)
    conv.state = BookingState.BOOKED.value

    result = {
        "appointmentId": appt.id,
        "salonId": salon.id,
        "branchId": appt.branch_id,
        "serviceName": service.name,
        "price": float(appt.price),
        "durationMinutes": appt.duration_minutes,
        "date": appt.date,
        "startTime": appt.start_time,
        "endTime": appt.end_time,
        "staffId": appt.staff_id,
        "staffName": appt.staff_name,
        "status": appt.status,
    }
    db.add(
        AIReceptionistActionAuditModel(
            salon_id=salon.id,
            conversation_id=conv.id,
            action_type="create_appointment",
            idempotency_key=idempotency_key,
            actor_type="customer",
            actor_id=resolved_customer_id,
            target_appointment_id=appt.id,
            status="succeeded",
            details_json=json.dumps(result),
        )
    )
    db.flush()
    return result


def reschedule_confirmed_appointment(
    db: Session,
    *,
    salon: SalonModel,
    conv: AIReceptionistConversationModel,
    appointment_id: str,
    new_date: str,
    new_start_time: str,
    idempotency_key: str,
) -> Dict[str, Any]:
    if not is_conversation_identity_trusted(conv, salon.id):
        raise HTTPException(status_code=403, detail="Trusted identity verification is required to reschedule an appointment.")

    existing_audit = (
        db.query(AIReceptionistActionAuditModel)
        .filter(AIReceptionistActionAuditModel.idempotency_key == idempotency_key)
        .first()
    )
    if existing_audit and existing_audit.status == "succeeded":
        return json.loads(existing_audit.details_json or "{}")

    appt = (
        db.query(AppointmentModel)
        .filter(
            AppointmentModel.id == appointment_id,
            AppointmentModel.salon_id == salon.id,
            AppointmentModel.customer_id == conv.customer_id,
        )
        .first()
    )
    if not appt:
        raise HTTPException(status_code=404, detail="Appointment not found for verified customer.")
    if (appt.status or "").lower() in ("cancelled", "completed"):
        raise HTTPException(status_code=400, detail=f"Cannot reschedule a {appt.status} appointment.")

    service = (
        db.query(ServiceModel)
        .filter(ServiceModel.id == appt.service_id, ServiceModel.salon_id == salon.id)
        .first()
    )
    if not service:
        raise HTTPException(status_code=404, detail="Service configuration not found.")

    slots = compute_available_slots(
        db,
        salon=salon,
        service=service,
        date_str=new_date,
        branch_id=conv.branch_id,
        exclude_appointment_id=appt.id,
    )
    matched = next((s for s in slots if s["startTime"] == new_start_time), None)
    if not matched:
        raise HTTPException(status_code=409, detail="Requested reschedule slot is not available.")

    appt.date = new_date
    appt.start_time = matched["startTime"]
    appt.end_time = matched["endTime"]
    appt.time = matched["startTime"]
    appt.staff_id = matched["staffId"]
    appt.staff_name = matched["staffName"]
    appt.status = "confirmed"

    result = {
        "appointmentId": appt.id,
        "serviceName": appt.service_name,
        "date": appt.date,
        "startTime": appt.start_time,
        "endTime": appt.end_time,
        "status": "rescheduled",
    }
    db.add(
        AIReceptionistActionAuditModel(
            salon_id=salon.id,
            conversation_id=conv.id,
            action_type="reschedule_appointment",
            idempotency_key=idempotency_key,
            actor_type="customer",
            actor_id=conv.customer_id,
            target_appointment_id=appt.id,
            status="succeeded",
            details_json=json.dumps(result),
        )
    )
    db.flush()
    return result


def cancel_confirmed_appointment(
    db: Session,
    *,
    salon: SalonModel,
    conv: AIReceptionistConversationModel,
    appointment_id: str,
    idempotency_key: str,
) -> Dict[str, Any]:
    if not is_conversation_identity_trusted(conv, salon.id):
        raise HTTPException(status_code=403, detail="Trusted identity verification is required to cancel an appointment.")

    existing_audit = (
        db.query(AIReceptionistActionAuditModel)
        .filter(AIReceptionistActionAuditModel.idempotency_key == idempotency_key)
        .first()
    )
    if existing_audit and existing_audit.status == "succeeded":
        return json.loads(existing_audit.details_json or "{}")

    appt = (
        db.query(AppointmentModel)
        .filter(
            AppointmentModel.id == appointment_id,
            AppointmentModel.salon_id == salon.id,
            AppointmentModel.customer_id == conv.customer_id,
        )
        .first()
    )
    if not appt:
        raise HTTPException(status_code=404, detail="Appointment not found for verified customer.")
    if (appt.status or "").lower() in ("cancelled", "completed"):
        raise HTTPException(status_code=400, detail=f"Appointment is already {appt.status}.")

    appt.status = "cancelled"
    result = {
        "appointmentId": appt.id,
        "serviceName": appt.service_name,
        "date": appt.date,
        "startTime": appt.start_time,
        "status": "cancelled",
    }
    db.add(
        AIReceptionistActionAuditModel(
            salon_id=salon.id,
            conversation_id=conv.id,
            action_type="cancel_appointment",
            idempotency_key=idempotency_key,
            actor_type="customer",
            actor_id=conv.customer_id,
            target_appointment_id=appt.id,
            status="succeeded",
            details_json=json.dumps(result),
        )
    )
    db.flush()
    return result
