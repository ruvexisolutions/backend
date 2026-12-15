"""Shared helpers for excluding salon staff and team user identities from Customer CRM."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Set, Tuple
from sqlalchemy.orm import Session

from app.core.models import StaffModel, UserModel


def normalize_contact_phone(phone: Any) -> str:
    """Returns canonical tail phone digits (last 10 digits if >=10, else digits if >=7)."""
    digits = "".join(ch for ch in str(phone or "") if ch.isdigit())
    if len(digits) >= 10:
        return digits[-10:]
    if len(digits) >= 7:
        return digits
    return ""


def normalize_contact_email(email: Any) -> str:
    """Returns lowercased stripped email when structurally valid, else empty string."""
    val = str(email or "").strip().lower()
    return val if "@" in val else ""


def normalize_contact_name(name: Any) -> str:
    """Returns lowercased whitespace-collapsed person name."""
    return " ".join(str(name or "").strip().lower().split())


@dataclass(frozen=True)
class TeamIdentityIndex:
    """Indexed contact identifiers for all StaffModel and UserModel rows in a salon."""

    phones: Set[str]
    emails: Set[str]
    members_by_name: Dict[str, List[Tuple[str, str]]]


def collect_team_identities(db: Session, salon_id: str) -> TeamIdentityIndex:
    """Loads normalized phones, emails, and names for all staff and users in a salon."""
    phones: Set[str] = set()
    emails: Set[str] = set()
    members_by_name: Dict[str, List[Tuple[str, str]]] = {}

    staff_rows = db.query(StaffModel).filter(StaffModel.salon_id == salon_id).all()
    user_rows = db.query(UserModel).filter(UserModel.salon_id == salon_id).all()

    for member in (*staff_rows, *user_rows):
        m_phone = normalize_contact_phone(getattr(member, "phone", ""))
        m_email = normalize_contact_email(getattr(member, "email", ""))
        m_name = normalize_contact_name(getattr(member, "name", ""))
        if m_phone:
            phones.add(m_phone)
        if m_email:
            emails.add(m_email)
        if m_name:
            members_by_name.setdefault(m_name, []).append((m_phone, m_email))

    return TeamIdentityIndex(
        phones=phones,
        emails=emails,
        members_by_name=members_by_name,
    )


def matches_team_identity(
    *,
    name: Any = "",
    phone: Any = "",
    email: Any = "",
    notes: Any = "",
    team: TeamIdentityIndex,
    match_full_name_without_conflict: bool = True,
) -> bool:
    """Returns True when a contact record matches a salon staff member or team user."""
    c_phone = normalize_contact_phone(phone)
    c_email = normalize_contact_email(email)
    c_name = normalize_contact_name(name)

    if c_phone and c_phone in team.phones:
        return True
    if c_email and c_email in team.emails:
        return True
    if not c_name or c_name not in team.members_by_name:
        return False

    # Same name with no valid phone or email indicates an orphaned non-customer entry.
    if not c_phone and not c_email:
        return True

    notes_lower = str(notes or "").lower()
    is_auto_checkout = "auto-registered during checkout" in notes_lower

    for m_phone, m_email in team.members_by_name[c_name]:
        phone_conflict = bool(c_phone and m_phone and c_phone != m_phone)
        email_conflict = bool(c_email and m_email and c_email != m_email)
        if phone_conflict or email_conflict:
            continue
        if (not m_phone and not m_email) or is_auto_checkout:
            return True
        if match_full_name_without_conflict and " " in c_name:
            return True

    return False


def is_team_member_contact(
    db: Session,
    salon_id: str,
    *,
    name: Any = "",
    phone: Any = "",
    email: Any = "",
    notes: Any = "",
    match_full_name_without_conflict: bool = True,
) -> bool:
    """Checks whether a single candidate contact belongs to salon staff or users."""
    team = collect_team_identities(db, salon_id)
    return matches_team_identity(
        name=name,
        phone=phone,
        email=email,
        notes=notes,
        team=team,
        match_full_name_without_conflict=match_full_name_without_conflict,
    )


def filter_out_staff_customers(
    db: Session,
    salon_id: str,
    customers: Iterable[Any],
) -> List[Any]:
    """Filters out CustomerModel rows matching any salon StaffModel or UserModel identity."""
    cust_list = list(customers)
    if not cust_list:
        return []
    team = collect_team_identities(db, salon_id)
    if not team.phones and not team.emails and not team.members_by_name:
        return cust_list
    return [
        c
        for c in cust_list
        if not matches_team_identity(
            name=getattr(c, "name", ""),
            phone=getattr(c, "phone", ""),
            email=getattr(c, "email", ""),
            notes=getattr(c, "notes", ""),
            team=team,
            match_full_name_without_conflict=True,
        )
    ]
