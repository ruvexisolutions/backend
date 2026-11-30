"""Tenant- and branch-scoped read-only tool executor for S2-07 AI Receptionist."""

import json
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional
from sqlalchemy.orm import Session

from app.core.models import (
    AIReceptionistConversationModel,
    AIReceptionistSettingsModel,
    AppointmentModel,
    BranchModel,
    SalonModel,
    ServiceModel,
    StaffModel,
    UserModel,
)
from app.services.ai_receptionist.booking_service import compute_available_slots, _parse_salon_timing
from app.services.ai_receptionist.config import DEFAULT_CLOSE_TIME, DEFAULT_OPEN_TIME
from app.services.ai_receptionist.customer_identity import is_conversation_identity_trusted
from app.services.ai_receptionist.tool_registry import get_tool_spec


def _find_matching_services(db: Session, salon_id: str, query: str) -> List[ServiceModel]:
    services = (
        db.query(ServiceModel)
        .filter(ServiceModel.salon_id == salon_id, ServiceModel.is_active == True)
        .order_by(ServiceModel.name.asc())
        .all()
    )
    q = (query or "").strip().lower()
    if not q:
        return services
    exact = [s for s in services if q in (s.name or "").lower()]
    return exact or services


def execute_receptionist_tool(
    db: Session,
    *,
    salon: SalonModel,
    conv: AIReceptionistConversationModel,
    settings: AIReceptionistSettingsModel,
    tool_name: str,
    arguments: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    spec = get_tool_spec(tool_name)
    args = arguments or {}

    if spec.requires_identity_verification and not is_conversation_identity_trusted(conv, salon.id):
        return {
            "tool": tool_name,
            "verified": False,
            "requiresIdentityVerification": True,
            "message": "Trusted identity verification is required before viewing personal appointments.",
        }

    if tool_name == "get_salon_profile":
        return {
            "tool": tool_name,
            "salonName": salon.name,
            "address": salon.address or "Contact salon for address",
            "phone": salon.phone or "",
            "currency": salon.currency or "INR",
        }

    if tool_name == "get_branch_information":
        branches = db.query(BranchModel).filter(BranchModel.salon_id == salon.id, BranchModel.is_active == True).all()
        return {
            "tool": tool_name,
            "branches": [
                {"id": b.id, "name": b.name, "address": b.address or salon.address or "", "chairs": b.chairs}
                for b in branches
            ],
            "multiBranch": len(branches) > 1,
        }

    if tool_name == "get_salon_opening_hours":
        open_m, close_m, is_closed = _parse_salon_timing(salon.timing, datetime.utcnow().date())
        return {
            "tool": tool_name,
            "openTime": f"{open_m // 60:02d}:{open_m % 60:02d}",
            "closeTime": f"{close_m // 60:02d}:{close_m % 60:02d}",
            "timingDisplay": salon.timing or f"{DEFAULT_OPEN_TIME} - {DEFAULT_CLOSE_TIME}",
            "closedToday": is_closed,
        }

    if tool_name == "get_service_catalogue":
        services = (
            db.query(ServiceModel)
            .filter(ServiceModel.salon_id == salon.id, ServiceModel.is_active == True, ServiceModel.is_online_bookable == True)
            .order_by(ServiceModel.name.asc())
            .limit(30)
            .all()
        )
        return {
            "tool": tool_name,
            "currency": salon.currency or "INR",
            "services": [
                {
                    "id": s.id,
                    "name": s.name,
                    "category": s.category,
                    "price": float(s.price or 0.0),
                    "durationMinutes": int(s.duration_minutes or 45),
                }
                for s in services
            ],
        }

    if tool_name in ("get_service_price", "get_service_duration"):
        query = str(args.get("service_name") or args.get("query") or "")
        matches = _find_matching_services(db, salon.id, query)[:5]
        return {
            "tool": tool_name,
            "currency": salon.currency or "INR",
            "matches": [
                {
                    "id": s.id,
                    "name": s.name,
                    "price": float(s.price or 0.0),
                    "durationMinutes": int(s.duration_minutes or 45),
                }
                for s in matches
            ],
        }

    if tool_name == "get_staff_service_eligibility":
        q = db.query(StaffModel).filter(StaffModel.salon_id == salon.id, StaffModel.is_active == True)
        if conv.branch_id:
            q = q.filter((StaffModel.branch_id == conv.branch_id) | (StaffModel.branch_id == None))
        staff = [
            st for st in q.order_by(StaffModel.name.asc()).limit(20).all()
            if (st.status or "").lower() not in ("on_leave", "day_off", "off_duty", "break", "inactive")
        ]
        return {
            "tool": tool_name,
            "branchId": conv.branch_id,
            "staff": [{"id": st.id, "name": st.name} for st in staff],
        }

    if tool_name == "get_public_booking_policies":
        return {
            "tool": tool_name,
            "policies": settings.booking_policies,
        }

    if tool_name == "get_public_faq":
        try:
            faqs = json.loads(settings.faq_json or "[]")
        except Exception:
            faqs = []
        return {"tool": tool_name, "faqs": faqs[:20]}

    if tool_name == "get_available_appointment_slots":
        service_query = str(args.get("service_name") or args.get("service_id") or "")
        date_str = str(args.get("date") or (datetime.utcnow() + timedelta(days=1)).strftime("%Y-%m-%d"))
        time_window = args.get("time_window")
        branch_id = args.get("branch_id") or conv.branch_id

        branches = db.query(BranchModel).filter(BranchModel.salon_id == salon.id, BranchModel.is_active == True).all()
        if len(branches) > 1 and not branch_id:
            return {
                "tool": tool_name,
                "needsBranchSelection": True,
                "branches": [{"id": b.id, "name": b.name} for b in branches],
            }

        services = _find_matching_services(db, salon.id, service_query)
        if not services:
            return {"tool": tool_name, "slots": [], "message": "No matching active service found."}
        service = services[0]
        slots = compute_available_slots(
            db,
            salon=salon,
            service=service,
            date_str=date_str,
            branch_id=branch_id,
            time_window=time_window,
        )
        return {
            "tool": tool_name,
            "serviceId": service.id,
            "serviceName": service.name,
            "price": float(service.price or 0.0),
            "durationMinutes": int(service.duration_minutes or 45),
            "branchId": branch_id,
            "date": date_str,
            "slots": slots[:8],
        }

    if tool_name == "lookup_customer_appointments":
        appts = (
            db.query(AppointmentModel)
            .filter(
                AppointmentModel.salon_id == salon.id,
                AppointmentModel.customer_id == conv.customer_id,
            )
            .order_by(AppointmentModel.date.desc(), AppointmentModel.start_time.desc())
            .limit(10)
            .all()
        )
        return {
            "tool": tool_name,
            "verified": True,
            "appointments": [
                {
                    "appointmentId": a.id,
                    "serviceName": a.service_name,
                    "date": a.date,
                    "startTime": a.start_time or a.time,
                    "endTime": a.end_time,
                    "branchId": a.branch_id,
                    "status": a.status,
                    "price": float(a.price or 0.0),
                }
                for a in appts
            ],
        }

    raise ValueError(f"Unhandled tool '{tool_name}'.")
