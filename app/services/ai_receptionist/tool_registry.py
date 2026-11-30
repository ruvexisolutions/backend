"""Read-only tool registry for S2-07 AI Receptionist."""

from dataclasses import dataclass
from typing import Dict, List


@dataclass(frozen=True)
class ReceptionistToolSpec:
    name: str
    description: str
    read_only: bool = True
    requires_identity_verification: bool = False


RECEPTIONIST_TOOL_SPECS: Dict[str, ReceptionistToolSpec] = {
    "get_salon_profile": ReceptionistToolSpec(
        name="get_salon_profile",
        description="Returns public salon name, address, phone, and currency.",
    ),
    "get_branch_information": ReceptionistToolSpec(
        name="get_branch_information",
        description="Lists active salon branches and addresses.",
    ),
    "get_salon_opening_hours": ReceptionistToolSpec(
        name="get_salon_opening_hours",
        description="Returns salon opening and closing hours.",
    ),
    "get_service_catalogue": ReceptionistToolSpec(
        name="get_service_catalogue",
        description="Lists active online-bookable services with prices and durations.",
    ),
    "get_service_price": ReceptionistToolSpec(
        name="get_service_price",
        description="Looks up the exact backend price for a named service.",
    ),
    "get_service_duration": ReceptionistToolSpec(
        name="get_service_duration",
        description="Looks up the exact backend duration for a named service.",
    ),
    "get_staff_service_eligibility": ReceptionistToolSpec(
        name="get_staff_service_eligibility",
        description="Lists active customer-facing stylists/staff for the salon or selected branch.",
    ),
    "get_public_booking_policies": ReceptionistToolSpec(
        name="get_public_booking_policies",
        description="Returns salon booking, arrival, and cancellation policies.",
    ),
    "get_public_faq": ReceptionistToolSpec(
        name="get_public_faq",
        description="Returns approved salon FAQs.",
    ),
    "get_available_appointment_slots": ReceptionistToolSpec(
        name="get_available_appointment_slots",
        description="Computes real available appointment slots for a service, date, and branch.",
    ),
    "lookup_customer_appointments": ReceptionistToolSpec(
        name="lookup_customer_appointments",
        description="Lists upcoming appointments for an identity-verified customer.",
        requires_identity_verification=True,
    ),
}


def get_tool_spec(tool_name: str) -> ReceptionistToolSpec:
    spec = RECEPTIONIST_TOOL_SPECS.get(tool_name)
    if not spec:
        raise ValueError(f"Tool '{tool_name}' is not an approved AI Receptionist tool.")
    return spec


def list_public_tool_descriptions() -> List[Dict[str, str]]:
    return [{"name": s.name, "description": s.description} for s in RECEPTIONIST_TOOL_SPECS.values()]
