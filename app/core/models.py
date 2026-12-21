import json
import uuid
from typing import Optional, List, Dict, Any
from datetime import datetime, timedelta
from sqlalchemy import (
    Column,
    String,
    Integer,
    Float,
    Boolean,
    Text,
    DateTime,
    ForeignKey,
    UniqueConstraint,
    Index,
)
from .database import Base

class SalonModel(Base):
    __tablename__ = "salons"

    id = Column(String(64), primary_key=True, default=lambda: f"sln_{uuid.uuid4().hex[:12]}")
    name = Column(String(255), nullable=False)
    slug = Column(String(128), unique=True, index=True)
    branch = Column(String(128), default="Main Branch")
    city = Column(String(128), default="")
    currency = Column(String(10), default="₹")
    chairs = Column(Integer, default=8)
    category = Column(String(128), default="Luxury Hair Studio & Aesthetic Spa")
    logo_url = Column(Text, default="/logo.png")
    logo = Column(Text, default="/logo.png")
    tagline = Column(String(255), default="")
    banner_preset = Column(String(64), default="blurple-nitro")
    banner_url = Column(Text, nullable=True)
    banner_gradient = Column(String(255), nullable=True)
    accent_color = Column(String(32), default="#FACC15")
    gstin = Column(String(32), default="", nullable=True)
    auto_gst = Column(Boolean, default=False)
    phone = Column(String(32), default="")
    email = Column(String(128), default="")
    address = Column(String(255), default="")
    timing = Column(String(128), default="10:00 AM - 09:00 PM (All Days)")
    rating = Column(Float, default=4.9)
    review_count = Column(Integer, default=418)
    # Billing Workflow Mode: 'receptionist' (Front Desk) or 'staff_self_billing' (Stylist self-billing)
    billing_mode = Column(String(32), default="receptionist")

    # Geofence & Staff Attendance Location Pin (default 100m radius)
    latitude = Column(Float, nullable=True)
    longitude = Column(Float, nullable=True)
    geofence_radius_meters = Column(Integer, default=100)
    geofence_enabled = Column(Boolean, default=True)

    # Subscription & 7-Day Free Trial (Combined Web + Mobile App Packages)
    trial_started_at = Column(DateTime, default=datetime.utcnow)
    trial_ends_at = Column(DateTime, nullable=True, default=lambda: datetime.utcnow() + timedelta(days=7))
    subscription_status = Column(String(32), default="trial") # 'trial', 'active', 'expired', 'suspended'
    subscription_plan = Column(String(64), default="free_trial")
    addons_json = Column(Text, default="[]")
    feature_overrides_json = Column(Text, default="{}")

    # Settlement Banking & Dynamic UPI (Per-Salon Configured Direct Payment)
    upi_id = Column(String(128), nullable=True)
    upi_payee_name = Column(String(128), nullable=True)
    upi_enabled = Column(Boolean, default=False)
    cash_enabled = Column(Boolean, default=True)
    payment_instructions = Column(Text, nullable=True)
    bank_account_name = Column(String(128), nullable=True)
    bank_account_number = Column(String(64), nullable=True)
    bank_ifsc = Column(String(32), nullable=True)
    bank_name = Column(String(128), nullable=True)

    # Meta WhatsApp Cloud API credentials
    whatsapp_phone_number_id = Column(String(128), nullable=True)
    whatsapp_waba_id = Column(String(128), nullable=True)
    whatsapp_access_token = Column(Text, nullable=True)
    whatsapp_display_number = Column(String(32), nullable=True)
    whatsapp_verified_name = Column(String(128), nullable=True)
    whatsapp_quality_rating = Column(String(32), default="GREEN")
    whatsapp_status = Column(String(32), default="not_connected")
    whatsapp_webhook_verified = Column(Boolean, default=False)
    whatsapp_last_tested_at = Column(DateTime, nullable=True)
    whatsapp_error_message = Column(Text, nullable=True)
    whatsapp_templates_status = Column(String(64), default="APPROVED (3 Active)")

    def effective_trial_ends_at(self) -> Optional[datetime]:
        """Returns trial_ends_at if set; for legacy null trial_ends_at with trial_started_at, derives trial_started_at + 7 days."""
        if self.trial_ends_at is not None:
            return self.trial_ends_at
        if (self.subscription_status or "").strip().lower() == "trial" and self.trial_started_at is not None:
            return self.trial_started_at + timedelta(days=7)
        return None

    def is_trial_active(self, now: Optional[datetime] = None) -> bool:
        from .config import is_subscription_gating_enabled
        from .entitlements import has_full_access_override

        if has_full_access_override(salon=self):
            return True
        status_val = (self.subscription_status or "").strip().lower()
        if status_val == "suspended":
            return False
        if not is_subscription_gating_enabled():
            return True
        if status_val == "active":
            return True
        if status_val == "trial":
            effective_end = self.effective_trial_ends_at()
            if effective_end is None:
                return False
            current = now or datetime.utcnow()
            return current < effective_end
        return False

    def trial_days_left(self, now: Optional[datetime] = None) -> int:
        status_val = (self.subscription_status or "").strip().lower()
        if status_val != "trial":
            return 0
        effective_end = self.effective_trial_ends_at()
        if effective_end is None:
            return 0
        current = now or datetime.utcnow()
        if current >= effective_end:
            return 0
        delta = effective_end - current
        return max(0, delta.days)

    def to_dict(self):
        from .config import is_subscription_gating_enabled
        from .entitlements import resolve_salon_entitlements
        from .security import decrypt_secret
        status_val = (self.subscription_status or "trial").strip().lower()
        entitlements = resolve_salon_entitlements(self)
        is_active = True if entitlements.get("fullAccessOverride") else self.is_trial_active()
        days_left = 0 if entitlements.get("fullAccessOverride") else self.trial_days_left()
        effective_status = (
            "active"
            if (
                entitlements.get("fullAccessOverride")
                or (not is_subscription_gating_enabled() and status_val != "suspended")
            )
            else (self.subscription_status or "trial")
        )
        effective_plan = (
            "enterprise"
            if entitlements.get("fullAccessOverride")
            else (self.subscription_plan or "free_trial")
        )

        def mask_token(t: Optional[str]) -> Optional[str]:
            if not t:
                return None
            raw = decrypt_secret(t) or ""
            if not raw:
                return None
            if len(raw) <= 10:
                return "••••••••"
            return f"{raw[:4]}••••••••{raw[-4:]}"

        return {
            "id": self.id,
            "name": self.name,
            "slug": self.slug,
            "branch": self.branch,
            "city": self.city,
            "currency": self.currency,
            "chairs": self.chairs,
            "category": self.category,
            "logoUrl": self.logo_url,
            "logo": self.logo or self.logo_url,
            "tagline": self.tagline or "",
            "bannerPreset": self.banner_preset or "blurple-nitro",
            "bannerUrl": self.banner_url or "",
            "bannerGradient": self.banner_gradient or "",
            "accentColor": self.accent_color or "#FACC15",
            "gstin": self.gstin,
            "autoGst": self.auto_gst,
            "phone": self.phone,
            "email": self.email,
            "address": self.address,
            "timing": self.timing,
            "rating": self.rating,
            "reviewCount": self.review_count,
            "upiId": self.upi_id or "",
            "upiPayeeName": self.upi_payee_name or self.name,
            "upiEnabled": bool(self.upi_enabled and self.upi_id),
            "cashEnabled": self.cash_enabled if self.cash_enabled is not None else True,
            "paymentInstructions": self.payment_instructions or "",
            "paymentSettings": {
                "cashEnabled": self.cash_enabled if self.cash_enabled is not None else True,
                "upiEnabled": bool(self.upi_enabled and self.upi_id),
                "isUpiConfigured": bool(self.upi_id and self.upi_id.strip()),
                "upiId": self.upi_id or "",
                "upiPayeeName": self.upi_payee_name or self.name,
                "paymentInstructions": self.payment_instructions or "",
            },
            "bankAccountName": self.bank_account_name or self.name,
            "bankAccountNumber": self.bank_account_number or "",
            "bankIfsc": self.bank_ifsc or "",
            "bankName": self.bank_name or "",
            "trialStartedAt": self.trial_started_at.isoformat() if self.trial_started_at else None,
            "trialEndsAt": self.trial_ends_at.isoformat() if self.trial_ends_at else None,
            "subscriptionStatus": effective_status,
            "subscriptionPlan": effective_plan,
            "fullAccessOverride": bool(entitlements.get("fullAccessOverride")),
            "entitlements": entitlements,
            "addons": entitlements.get("addons", []),
            "featureOverrides": entitlements.get("featureOverrides", {}),
            "billingMode": (
                "staff_self_billing"
                if str(self.billing_mode or "").strip().lower() in ("staff_self_billing", "staff", "self_billing")
                else "receptionist"
            ),
            "isTrialActive": is_active,
            "trialDaysLeft": days_left,
            "latitude": self.latitude,
            "longitude": self.longitude,
            "geofenceRadiusMeters": int(self.geofence_radius_meters or 100),
            "geofenceEnabled": True if self.geofence_enabled is None else bool(self.geofence_enabled),
            "whatsapp": {
                "status": self.whatsapp_status or "not_connected",
                "displayNumber": self.whatsapp_display_number,
                "verifiedName": self.whatsapp_verified_name,
                "phoneNumberId": self.whatsapp_phone_number_id,
                "wabaId": self.whatsapp_waba_id,
                "qualityRating": self.whatsapp_quality_rating or "GREEN",
                "isConnected": bool(self.whatsapp_phone_number_id and self.whatsapp_access_token and self.whatsapp_status == "connected"),
                "isWebhookVerified": bool(self.whatsapp_webhook_verified),
                "lastTestedAt": self.whatsapp_last_tested_at.isoformat() if self.whatsapp_last_tested_at else None,
                "errorMessage": self.whatsapp_error_message,
                "templatesStatus": self.whatsapp_templates_status or ("Pending Template Sync" if self.whatsapp_status == "connected" else "unverified"),
                "maskedToken": mask_token(self.whatsapp_access_token),
            }
        }

class UserModel(Base):
    __tablename__ = "users"

    id = Column(String(64), primary_key=True, default=lambda: f"usr_{uuid.uuid4().hex[:12]}")
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False)
    branch_id = Column(String(64), nullable=True)
    name = Column(String(128), nullable=False)
    email = Column(String(128), unique=True, index=True, nullable=False)
    phone = Column(String(32), default="")
    password_hash = Column(String(256), default="")
    role = Column(String(32), default="SALON_MANAGER")
    is_active = Column(Boolean, default=True, nullable=False)
    token_version = Column(Integer, default=1, nullable=False)
    sessions_revoked_at = Column(DateTime, nullable=True)
    avatar = Column(String(512), default="")
    created_at = Column(DateTime, default=datetime.utcnow)

    def to_dict(self):
        # Normalize role for API consumers
        raw_role_upper = str(self.role or "").strip().upper()
        if raw_role_upper in ("OWNER", "MANAGER", "ADMIN", "SALON_MANAGER"):
            normalized_role = "SALON_MANAGER"
        elif raw_role_upper in ("RECEPTIONIST", "FRONT_DESK", "SALON_RECEPTIONIST"):
            normalized_role = "SALON_RECEPTIONIST"
        elif raw_role_upper in ("STAFF", "STYLIST", "SALON_STAFF"):
            normalized_role = "SALON_STAFF"
        else:
            normalized_role = raw_role_upper or "SALON_RECEPTIONIST"

        raw_name = (self.name or "").strip()
        display_name = raw_name
        if raw_name and (raw_name.islower() or raw_name.isupper()):
            display_name = " ".join([w.capitalize() for w in raw_name.split()])

        return {
            "id": self.id,
            "salonId": self.salon_id,
            "branchId": self.branch_id,
            "name": display_name or self.name,
            "email": self.email,
            "phone": self.phone,
            "role": normalized_role,
            "isActive": bool(getattr(self, "is_active", True)),
            "avatar": self.avatar or (display_name[0].upper() if display_name else "R"),
            "createdAt": self.created_at.isoformat() if self.created_at else None,
        }

class InvitationModel(Base):
    __tablename__ = "invitations"

    id = Column(String(64), primary_key=True, default=lambda: f"inv_{uuid.uuid4().hex[:12]}")
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False)
    branch_id = Column(String(64), nullable=True)
    email = Column(String(128), nullable=False)
    role = Column(String(32), default="SALON_RECEPTIONIST")
    token = Column(String(128), unique=True, index=True, nullable=False)
    expires_at = Column(DateTime, nullable=False)
    is_accepted = Column(Boolean, default=False)
    is_revoked = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "salonId": self.salon_id,
            "branchId": self.branch_id,
            "email": self.email,
            "role": self.role,
            "expiresAt": self.expires_at.isoformat() if self.expires_at else None,
            "isAccepted": self.is_accepted,
            "isRevoked": bool(getattr(self, "is_revoked", False)),
            "createdAt": self.created_at.isoformat() if self.created_at else None,
        }

class OTPModel(Base):
    __tablename__ = "otps"

    id = Column(String(64), primary_key=True, default=lambda: f"otp_{uuid.uuid4().hex[:12]}")
    phone = Column(String(128), nullable=True, index=True)
    email = Column(String(128), nullable=True, index=True)
    otp_hash = Column(String(256), nullable=False)
    expires_at = Column(DateTime, nullable=False)
    attempts = Column(Integer, default=0)
    is_used = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.utcnow)

class BranchModel(Base):
    __tablename__ = "branches"

    id = Column(String(64), primary_key=True, default=lambda: f"brn_{uuid.uuid4().hex[:12]}")
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False)
    name = Column(String(128), nullable=False)
    code = Column(String(32), default=lambda: f"BR_{uuid.uuid4().hex[:4].upper()}")
    address = Column(String(255), default="")
    city = Column(String(64), default="")
    phone = Column(String(32), default="")
    email = Column(String(128), default="")
    chairs = Column(Integer, default=6)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    # Per-branch UPI (overrides salon-level when set)
    upi_id = Column(String(128), nullable=True)
    upi_payee_name = Column(String(128), nullable=True)
    upi_enabled = Column(Boolean, default=False)
    # Optional per-branch billing mode override ('receptionist' | 'staff_self_billing')
    billing_mode = Column(String(32), nullable=True)
    # Optional per-branch geofence pin & radius override
    latitude = Column(Float, nullable=True)
    longitude = Column(Float, nullable=True)
    geofence_radius_meters = Column(Integer, nullable=True)
    geofence_enabled = Column(Boolean, nullable=True)

    def to_dict(self):
        raw_bm = str(self.billing_mode or "").strip().lower()
        branch_billing_mode = (
            "staff_self_billing"
            if raw_bm in ("staff_self_billing", "staff", "self_billing")
            else ("receptionist" if raw_bm in ("receptionist", "front_desk") else None)
        )
        return {
            "id": self.id,
            "salonId": self.salon_id,
            "name": self.name,
            "code": self.code or f"BR_{self.id[-4:].upper()}",
            "address": self.address,
            "city": self.city,
            "phone": self.phone,
            "email": self.email,
            "chairs": self.chairs,
            "isActive": self.is_active,
            "createdAt": self.created_at.isoformat() if self.created_at else None,
            "upiId": self.upi_id or "",
            "upiPayeeName": self.upi_payee_name or "",
            "upiEnabled": bool(self.upi_enabled and self.upi_id),
            "billingMode": branch_billing_mode,
            "latitude": self.latitude,
            "longitude": self.longitude,
            "geofenceRadiusMeters": int(self.geofence_radius_meters) if self.geofence_radius_meters is not None else None,
            "geofenceEnabled": self.geofence_enabled,
        }

class CustomerModel(Base):
    __tablename__ = "customers"

    id = Column(String(64), primary_key=True, default=lambda: f"cst_{uuid.uuid4().hex[:12]}")
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False)
    name = Column(String(128), nullable=False)
    phone = Column(String(32), nullable=False, index=True)
    email = Column(String(128), default="")
    gender = Column(String(32), default="female")
    birthday = Column(String(64), default="")
    total_visits = Column(Integer, default=0)
    visits_count = Column(Integer, default=0)
    total_spend = Column(Float, default=0.0)
    total_spent = Column(Float, default=0.0)
    loyalty_points = Column(Integer, default=50)
    loyalty_card_number = Column(String(32), unique=True, index=True, nullable=True)
    loyalty_stamps = Column(Integer, default=0)
    loyalty_lifetime_points = Column(Integer, default=0)
    last_visit_date = Column(String(64), default="")
    tags_json = Column(Text, default="[]")
    notes = Column(Text, default="")
    last_service = Column(String(128), default="")
    preferred_staff = Column(String(128), default="")
    assigned_staff_id = Column(String(64), default="")
    vip_tier = Column(String(64), default="Silver Member")
    membership_plan_id = Column(String(64), default="")
    membership_expires_at = Column(DateTime, nullable=True)
    branch_id = Column(String(64), default="")
    formula_notes = Column(Text, default="")
    patch_test_status = Column(String(64), default="Verified Safe")
    patch_test_date = Column(String(64), default="")
    allergies = Column(String(255), default="None Reported")
    wallet_balance = Column(Float, default=0.0) # Prepaid customer wallet credit balance
    rebooking_cadence_days = Column(Integer, default=28)
    whatsapp_opt_in = Column(Boolean, default=True)
    whatsapp_marketing_opt_in = Column(Boolean, default=True)
    whatsapp_last_inbound_at = Column(DateTime, nullable=True)
    created_at = Column(String(64), default=lambda: datetime.utcnow().isoformat())

    def to_dict(self):
        tags = []
        try:
            tags = json.loads(self.tags_json) if self.tags_json else []
        except Exception:
            tags = []
        return {
            "id": self.id,
            "salonId": self.salon_id,
            "name": self.name,
            "phone": self.phone,
            "email": self.email,
            "gender": self.gender,
            "birthday": self.birthday,
            "totalVisits": self.total_visits,
            "visitsCount": self.visits_count or self.total_visits,
            "totalSpend": self.total_spend,
            "totalSpent": self.total_spent or self.total_spend,
            "loyaltyPoints": self.loyalty_points,
            "loyaltyCardNumber": self.loyalty_card_number or "",
            "loyaltyStamps": self.loyalty_stamps or 0,
            "loyaltyLifetimePoints": self.loyalty_lifetime_points or 0,
            "walletBalance": self.wallet_balance or 0.0,
            "lastVisitDate": self.last_visit_date,
            "tags": tags,
            "notes": self.notes,
            "lastService": self.last_service,
            "preferredStaff": self.preferred_staff,
            "assignedStaffId": self.assigned_staff_id or "",
            "vipTier": self.vip_tier,
            "membershipPlanId": self.membership_plan_id or "",
            "membershipExpiresAt": self.membership_expires_at.isoformat() if self.membership_expires_at else None,
            "branchId": self.branch_id or "",
            "formulaNotes": self.formula_notes,
            "patchTestStatus": self.patch_test_status,
            "patchTestDate": self.patch_test_date,
            "allergies": self.allergies,
            "rebookingCadenceDays": self.rebooking_cadence_days,
            "whatsappOptIn": True if self.whatsapp_opt_in is None else bool(self.whatsapp_opt_in),
            "whatsappMarketingOptIn": True if self.whatsapp_marketing_opt_in is None else bool(self.whatsapp_marketing_opt_in),
            "whatsappLastInboundAt": self.whatsapp_last_inbound_at.isoformat() if self.whatsapp_last_inbound_at else None,
            "createdAt": self.created_at,
        }

class ServiceModel(Base):
    __tablename__ = "services"

    id = Column(String(64), primary_key=True, default=lambda: f"srv_{uuid.uuid4().hex[:12]}")
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False)
    category = Column(String(64), default="Hair")
    name = Column(String(128), nullable=False)
    duration_minutes = Column(Integer, default=45)
    buffer_minutes = Column(Integer, default=5)
    price = Column(Float, nullable=False)
    description = Column(Text, default="")
    material_used = Column(String(255), default="") # Average consumable material/product used per service (e.g. "60 ml Keratin Formula")
    material_item_id = Column(String(64), nullable=True) # Linked inventory stock item ID
    material_quantity = Column(Float, default=0.0) # Quantity consumed per service
    material_unit = Column(String(32), default="ml") # Unit (ml, g, ampoule, bottle)
    is_online_bookable = Column(Boolean, default=True)
    is_active = Column(Boolean, default=True)
    popular = Column(Boolean, default=False)
    image_url = Column(Text, default="")
    branch_prices_json = Column(Text, default="{}")

    def get_branch_prices(self) -> dict:
        import json
        raw = self.branch_prices_json or "{}"
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return {str(k): float(v) for k, v in parsed.items() if v is not None}
        except Exception:
            pass
        return {}

    def to_dict(self, branch_id: str | None = None):
        branch_prices = self.get_branch_prices()
        effective_price = branch_prices.get(branch_id, self.price) if branch_id else self.price
        return {
            "id": self.id,
            "salonId": self.salon_id,
            "category": self.category,
            "name": self.name,
            "durationMinutes": self.duration_minutes,
            "bufferMinutes": self.buffer_minutes,
            "price": effective_price,
            "basePrice": self.price,
            "branchPrices": branch_prices,
            "description": self.description,
            "materialUsed": self.material_used or "",
            "materialItemId": self.material_item_id or "",
            "materialQuantity": self.material_quantity or 0.0,
            "materialUnit": self.material_unit or "ml",
            "averageMaterialUsed": self.material_used or "",
            "isOnlineBookable": self.is_online_bookable,
            "isActive": self.is_active,
            "popular": self.popular,
            "imageUrl": self.image_url or "",
        }

class StaffModel(Base):
    __tablename__ = "staff"

    id = Column(String(64), primary_key=True, default=lambda: f"stf_{uuid.uuid4().hex[:12]}")
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False)
    branch_id = Column(String(64), nullable=True)
    name = Column(String(128), nullable=False)
    phone = Column(String(32), default="")
    email = Column(String(128), default="")
    role = Column(String(64), default="Senior Stylist")
    commission_rate = Column(Float, default=15.0)
    base_salary = Column(Float, default=0.0)
    salary_type = Column(String(32), default="commission_only")
    pay_cycle = Column(String(32), default="monthly")
    payout_upi = Column(String(128), default="")
    is_clocked_in = Column(Boolean, default=True)
    clocked_in_at = Column(String(64), default="")
    clocked_out_at = Column(String(64), default="")
    is_within_geofence = Column(Boolean, default=False)
    last_latitude = Column(Float, nullable=True)
    last_longitude = Column(Float, nullable=True)
    last_distance_meters = Column(Float, nullable=True)
    last_seen_at = Column(DateTime, nullable=True)
    left_geofence_at = Column(DateTime, nullable=True)
    today_earnings = Column(Float, default=0.0)
    today_commission = Column(Float, default=0.0)
    today_revenue = Column(Float, default=0.0)
    today_services_count = Column(Integer, default=0)
    total_services_completed = Column(Integer, default=0)
    is_active = Column(Boolean, default=True)
    avatar = Column(String(512), default="")
    specialties_json = Column(Text, default='["Hair Specialist"]')
    status = Column(String(32), default="clocked_in")
    rating = Column(Float, default=None, nullable=True)

    def to_dict(self):
        specialty = ["Hair Specialist"]
        try:
            specialty = json.loads(self.specialties_json) if self.specialties_json else ["Hair Specialist"]
        except Exception:
            specialty = ["Hair Specialist"]
        return {
            "id": self.id,
            "salonId": self.salon_id,
            "branchId": self.branch_id,
            "name": self.name,
            "phone": self.phone,
            "email": self.email,
            "role": self.role,
            "commissionRate": self.commission_rate,
            "baseSalary": self.base_salary or 0.0,
            "salaryType": self.salary_type or "commission_only",
            "payCycle": self.pay_cycle or "monthly",
            "payoutUpi": self.payout_upi or "",
            "isClockedIn": self.is_clocked_in,
            "clockedInAt": self.clocked_in_at,
            "clockedOutAt": self.clocked_out_at or "",
            "isWithinGeofence": bool(self.is_within_geofence),
            "lastLatitude": self.last_latitude,
            "lastLongitude": self.last_longitude,
            "lastDistanceMeters": round(float(self.last_distance_meters), 1) if self.last_distance_meters is not None else None,
            "lastSeenAt": self.last_seen_at.isoformat() if self.last_seen_at else None,
            "leftGeofenceAt": self.left_geofence_at.isoformat() if self.left_geofence_at else None,
            "todayEarnings": self.today_earnings,
            "todayCommission": self.today_commission,
            "todayRevenue": self.today_revenue,
            "todayServicesCount": self.today_services_count,
            "totalServicesCompleted": self.total_services_completed,
            "isActive": self.is_active,
            "avatar": self.avatar,
            "specialty": specialty,
            "status": self.status,
            "rating": self.rating,
        }

class InventoryModel(Base):
    __tablename__ = "inventory"
    __table_args__ = (
        UniqueConstraint("salon_id", "sku", name="uq_inventory_salon_sku"),
    )

    id = Column(String(64), primary_key=True, default=lambda: f"inv_{uuid.uuid4().hex[:12]}")
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False)
    name = Column(String(128), nullable=False)
    category = Column(String(64), default="Hair Care")
    sku = Column(String(64), index=True)
    current_stock = Column(Integer, default=10)
    baseline_stock = Column(Integer, nullable=True)
    min_threshold = Column(Integer, default=5)
    cost_price = Column(Float, default=0.0)
    selling_price = Column(Float, default=0.0)
    retail_price = Column(Float, default=0.0)
    brand = Column(String(64), default="Salon Professional")
    usage_type = Column(String(64), default="Salon Professional")
    unit = Column(String(32), default="bottle")
    supplier = Column(String(128), default="Official Distributor")
    last_restocked = Column(String(64), default="")

    def stock_percentage(self) -> int:
        curr = max(0, int(self.current_stock or 0))
        base = int(self.baseline_stock or 0)
        if base > 0:
            return max(0, min(100, round((curr * 100) / base)))
        min_thr = int(self.min_threshold or 0)
        if curr <= 0:
            return 0
        if min_thr > 0 and curr <= min_thr:
            return min(29, max(1, round((curr * 100) / max(1, min_thr * 4))))
        return 100

    def is_running_out_of_stock(self) -> bool:
        curr = int(self.current_stock or 0)
        if curr <= 0:
            return True
        base = int(self.baseline_stock or 0)
        if base > 0:
            return (curr * 100) < (base * 30)
        min_thr = int(self.min_threshold or 0)
        return curr <= min_thr

    def to_dict(self):
        curr = int(self.current_stock or 0)
        pct = self.stock_percentage()
        is_low = self.is_running_out_of_stock()
        unit_label = self.unit or "unit"
        return {
            "id": self.id,
            "salonId": self.salon_id,
            "name": self.name,
            "category": self.category,
            "sku": self.sku,
            "currentStock": self.current_stock,
            "baselineStock": self.baseline_stock if self.baseline_stock is not None else curr,
            "stockPercentage": pct,
            "isLowStock": is_low,
            "lowStockMessage": (
                f"{self.name} is running out of stock ({pct}% left — {curr} {unit_label} remaining)"
                if is_low
                else None
            ),
            "minThreshold": self.min_threshold,
            "costPrice": self.cost_price,
            "sellingPrice": self.selling_price,
            "retailPrice": self.retail_price or self.selling_price,
            "brand": self.brand,
            "usageType": self.usage_type,
            "unit": self.unit,
            "supplier": self.supplier,
            "lastRestocked": self.last_restocked,
        }

class AppointmentModel(Base):
    __tablename__ = "appointments"

    id = Column(String(64), primary_key=True, default=lambda: f"apt_{uuid.uuid4().hex[:12]}")
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False)
    branch_id = Column(String(64), default="Flagship")
    customer_id = Column(String(64), nullable=False)
    customer_name = Column(String(128), nullable=False)
    customer_phone = Column(String(32), default="")
    staff_id = Column(String(64), default="")
    staff_name = Column(String(128), default="")
    service_id = Column(String(64), default="")
    service_name = Column(String(128), default="")
    date = Column(String(32), default="")
    start_time = Column(String(32), default="11:00")
    end_time = Column(String(32), default="11:45")
    time = Column(String(32), default="11:00 AM")
    duration_minutes = Column(Integer, default=45)
    price = Column(Float, default=0.0)
    chair_number = Column(Integer, default=1)
    status = Column(String(32), default="confirmed")
    source = Column(String(32), default="website")
    services_json = Column(Text, default="[]")
    notes = Column(Text, default="")
    created_at = Column(String(64), default=lambda: datetime.utcnow().isoformat())

    def to_dict(self):
        services_list = []
        try:
            parsed = json.loads(self.services_json) if self.services_json else []
            if isinstance(parsed, list):
                services_list = [s for s in parsed if isinstance(s, dict)]
        except Exception:
            services_list = []
        if not services_list and (self.service_name or "").strip():
            services_list = [
                {
                    "id": self.service_id or "",
                    "serviceId": self.service_id or "",
                    "name": self.service_name,
                    "price": float(self.price or 0.0),
                    "durationMinutes": int(self.duration_minutes or 45),
                    "staffId": self.staff_id or "",
                    "staffName": self.staff_name or "",
                    "status": self.status or "confirmed",
                }
            ]
        return {
            "id": self.id,
            "salonId": self.salon_id,
            "branchId": self.branch_id,
            "customerId": self.customer_id,
            "customerName": self.customer_name,
            "customerPhone": self.customer_phone,
            "staffId": self.staff_id,
            "staffName": self.staff_name,
            "serviceId": self.service_id,
            "serviceName": self.service_name,
            "servicesList": services_list,
            "date": self.date,
            "startTime": self.start_time,
            "endTime": self.end_time,
            "time": self.time,
            "durationMinutes": self.duration_minutes,
            "price": self.price,
            "chairNumber": self.chair_number,
            "status": self.status,
            "source": self.source,
            "notes": self.notes,
            "createdAt": self.created_at,
        }

class InvoiceModel(Base):
    __tablename__ = "invoices"
    __table_args__ = (
        UniqueConstraint("salon_id", "idempotency_key", name="uq_invoices_salon_idempotency"),
    )

    id = Column(String(64), primary_key=True, default=lambda: f"inv_{uuid.uuid4().hex[:12]}")
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False)
    branch_id = Column(String(64), default="")
    invoice_number = Column(String(64), unique=True, index=True, nullable=False)
    customer_id = Column(String(64), default="cst_walkin")
    customer_name = Column(String(128), nullable=False)
    customer_phone = Column(String(32), default="")
    staff_id = Column(String(64), default="")
    staff_name = Column(String(128), default="")
    items_json = Column(Text, default="[]")
    subtotal = Column(Float, default=0.0)
    discount_percent = Column(Float, default=0.0)
    discount_amount = Column(Float, default=0.0)
    tax_percent = Column(Float, default=0.0)
    cgst = Column(Float, default=0.0)
    sgst = Column(Float, default=0.0)
    tax_amount = Column(Float, default=0.0)
    grand_total = Column(Float, default=0.0)
    payment_method = Column(String(32), default="UPI")
    payment_breakdown_json = Column(Text, default="{}")
    status = Column(String(32), default="paid") # 'paid', 'refunded', 'partially_paid', 'cancelled', 'pending'
    amount_received = Column(Float, default=0.0)
    change_given = Column(Float, default=0.0)
    verified_by_name = Column(String(128), nullable=True)
    verified_by_user_id = Column(String(64), nullable=True)
    payment_reference = Column(String(128), nullable=True)
    paid_at = Column(DateTime, nullable=True)
    refund_amount = Column(Float, default=0.0)
    refund_reason = Column(Text, nullable=True)
    refunded_at = Column(DateTime, nullable=True)
    points_redeemed = Column(Integer, default=0)
    points_discount = Column(Float, default=0.0)
    points_earned = Column(Integer, nullable=True)
    points_reversed = Column(Integer, default=0)
    tip_amount = Column(Float, default=0.0)
    membership_discount_percent = Column(Float, default=0.0)
    membership_discount_amount = Column(Float, default=0.0)
    membership_tier_snapshot = Column(String(64), default="")
    edited_at = Column(DateTime, nullable=True)
    edited_by_user_id = Column(String(64), nullable=True)
    edited_by_name = Column(String(128), nullable=True)
    edit_history_json = Column(Text, default="[]")
    notes = Column(Text, default="")
    idempotency_key = Column(String(128), nullable=True, index=True)
    date = Column(String(64), default="")
    created_at = Column(String(64), default=lambda: datetime.utcnow().isoformat())

    def to_dict(self):
        items = []
        breakdown = {}
        try:
            items = json.loads(self.items_json) if self.items_json else []
        except Exception:
            items = []
        try:
            breakdown = json.loads(self.payment_breakdown_json) if self.payment_breakdown_json else {}
        except Exception:
            breakdown = {}
        try:
            edit_history = json.loads(self.edit_history_json) if self.edit_history_json else []
        except Exception:
            edit_history = []
        return {
            "id": self.id,
            "invoiceNumber": self.invoice_number,
            "salonId": self.salon_id,
            "branchId": self.branch_id or "",
            "customerId": self.customer_id,
            "customerName": self.customer_name,
            "customerPhone": self.customer_phone,
            "staffId": self.staff_id,
            "staffName": self.staff_name,
            "items": items,
            "subtotal": self.subtotal,
            "discountPercent": self.discount_percent,
            "discountAmount": self.discount_amount,
            "discount": self.discount_amount,
            "taxPercent": self.tax_percent,
            "cgst": self.cgst,
            "sgst": self.sgst,
            "taxAmount": self.tax_amount,
            "gstAmount": self.tax_amount,
            "grandTotal": self.grand_total,
            "total": self.grand_total,
            "paymentMethod": self.payment_method,
            "paymentBreakdown": breakdown,
            "splitDetails": breakdown,
            "status": self.status,
            "paymentStatus": self.status,
            "amountReceived": self.amount_received or 0.0,
            "changeGiven": self.change_given or 0.0,
            "verifiedByName": self.verified_by_name,
            "verifiedByUserId": self.verified_by_user_id,
            "paymentReference": self.payment_reference,
            "paidAt": self.paid_at.isoformat() if self.paid_at else None,
            "refundAmount": self.refund_amount or 0.0,
            "refundReason": self.refund_reason,
            "refundedAt": self.refunded_at.isoformat() if self.refunded_at else None,
            "pointsRedeemed": self.points_redeemed or 0,
            "pointsDiscount": self.points_discount or 0.0,
            "pointsEarned": self.points_earned if self.points_earned is not None else 0,
            "pointsReversed": self.points_reversed or 0,
            "tipAmount": self.tip_amount or 0.0,
            "membershipDiscountPercent": self.membership_discount_percent or 0.0,
            "membershipDiscountAmount": self.membership_discount_amount or 0.0,
            "membershipTierSnapshot": self.membership_tier_snapshot or "",
            "editedAt": self.edited_at.isoformat() if self.edited_at else None,
            "editedByUserId": self.edited_by_user_id,
            "editedByName": self.edited_by_name,
            "editHistory": edit_history,
            "notes": self.notes,
            "date": self.date,
            "createdAt": self.created_at,
        }

class FollowUpModel(Base):
    __tablename__ = "followups"

    id = Column(String(64), primary_key=True, default=lambda: f"flw_{uuid.uuid4().hex[:12]}")
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False)
    customer_id = Column(String(64), default="")
    customer_name = Column(String(128), default="")
    customer_phone = Column(String(32), default="")
    service_name = Column(String(128), default="")
    trigger_reason = Column(String(128), default="")
    suggested_message = Column(Text, default="")
    status = Column(String(32), default="pending")
    due_date = Column(String(32), default="")
    campaign_type = Column(String(64), default="Rebooking Reminder")
    discount_offer = Column(String(64), default="")
    created_at = Column(String(64), default=lambda: datetime.utcnow().isoformat())

    def to_dict(self):
        return {
            "id": self.id,
            "salonId": self.salon_id,
            "customerId": self.customer_id,
            "customerName": self.customer_name,
            "customerPhone": self.customer_phone,
            "serviceName": self.service_name,
            "triggerReason": self.trigger_reason,
            "suggestedMessage": self.suggested_message,
            "status": self.status,
            "dueDate": self.due_date,
            "campaignType": self.campaign_type,
            "discountOffer": self.discount_offer,
            "createdAt": self.created_at,
        }

class FeedbackModel(Base):
    __tablename__ = "feedbacks"

    id = Column(String(64), primary_key=True, default=lambda: f"fb_{uuid.uuid4().hex[:12]}")
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False)
    customer_name = Column(String(128), nullable=False)
    customer_phone = Column(String(32), default="")
    staff_name = Column(String(128), default="")
    service_name = Column(String(128), default="")
    rating = Column(Integer, default=5)
    comment = Column(Text, default="")
    date = Column(String(64), default="")
    tags_json = Column(Text, default="[]")
    created_at = Column(DateTime, default=datetime.utcnow)

    def to_dict(self):
        tags = []
        try:
            tags = json.loads(self.tags_json) if self.tags_json else []
        except Exception:
            tags = []
        return {
            "id": self.id,
            "salonId": self.salon_id,
            "customerName": self.customer_name,
            "customerPhone": self.customer_phone or "",
            "staffName": self.staff_name,
            "serviceName": self.service_name,
            "rating": self.rating,
            "serviceRating": self.rating,
            "comment": self.comment,
            "date": self.date,
            "improvementTags": tags,
            "tags": tags,
        }

class WhatsAppMessageModel(Base):
    __tablename__ = "whatsapp_messages"

    id = Column(String(64), primary_key=True, default=lambda: f"wmsg_{uuid.uuid4().hex[:12]}")
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    recipient_phone = Column(String(32), nullable=False)
    customer_name = Column(String(128), default="Valued Client")
    message_type = Column(String(64), nullable=False) # 'bill_receipt', 'appointment_confirmation', 'appointment_reminder', 'retention_campaign'
    template_name = Column(String(64), default="Ruvexi_service_receipt")
    meta_message_id = Column(String(128), nullable=True, index=True)
    status = Column(String(32), default="sent") # 'sent', 'delivered', 'read', 'failed'
    idempotency_key = Column(String(128), nullable=True, index=True)
    error_details = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "salonId": self.salon_id,
            "recipientPhone": self.recipient_phone,
            "customerName": self.customer_name,
            "messageType": self.message_type,
            "templateName": self.template_name,
            "metaMessageId": self.meta_message_id,
            "status": self.status,
            "idempotencyKey": self.idempotency_key,
            "errorDetails": self.error_details,
            "createdAt": self.created_at.isoformat() if self.created_at else None,
            "updatedAt": self.updated_at.isoformat() if self.updated_at else None,
        }

class CashRegisterShiftModel(Base):
    __tablename__ = "cash_register_shifts"

    id = Column(String(64), primary_key=True, default=lambda: f"shift_{uuid.uuid4().hex[:12]}")
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    branch_id = Column(String(64), nullable=True)
    opened_by_user_id = Column(String(64), nullable=True)
    opened_by_name = Column(String(128), default="Front Desk Cashier")
    closed_by_user_id = Column(String(64), nullable=True)
    closed_by_name = Column(String(128), nullable=True)
    opening_float = Column(Float, default=2000.0) # Starting cash in drawer
    cash_sales = Column(Float, default=0.0)
    upi_sales = Column(Float, default=0.0)
    card_sales = Column(Float, default=0.0)
    total_sales = Column(Float, default=0.0)
    expected_cash = Column(Float, default=2000.0) # opening_float + cash_sales
    counted_cash = Column(Float, nullable=True) # Actual counted cash at close
    cash_variance = Column(Float, default=0.0) # counted_cash - expected_cash
    status = Column(String(32), default="open") # 'open', 'closed'
    notes = Column(Text, default="")
    opened_at = Column(DateTime, default=datetime.utcnow)
    closed_at = Column(DateTime, nullable=True)

    def to_dict(self):
        return {
            "id": self.id,
            "salonId": self.salon_id,
            "branchId": self.branch_id,
            "openedByUserId": self.opened_by_user_id,
            "openedByName": self.opened_by_name,
            "closedByUserId": self.closed_by_user_id,
            "closedByName": self.closed_by_name,
            "openingFloat": self.opening_float,
            "cashSales": self.cash_sales,
            "upiSales": self.upi_sales,
            "cardSales": self.card_sales,
            "totalSales": self.total_sales,
            "expectedCash": self.expected_cash,
            "countedCash": self.counted_cash,
            "cashVariance": self.cash_variance,
            "status": self.status,
            "notes": self.notes,
            "openedAt": self.opened_at.isoformat() if self.opened_at else None,
            "closedAt": self.closed_at.isoformat() if self.closed_at else None,
        }

class ExpenseModel(Base):
    __tablename__ = "expenses"

    id = Column(String(64), primary_key=True, default=lambda: f"exp_{uuid.uuid4().hex[:12]}")
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    branch_id = Column(String(64), default="")
    title = Column(String(128), nullable=False)
    category = Column(String(64), default="Supplies") # 'Supplies', 'Laundry', 'Refreshments', 'Utilities', 'Maintenance', 'Marketing'
    amount = Column(Float, nullable=False)
    payment_method = Column(String(32), default="Cash") # 'Cash', 'UPI', 'Bank Transfer'
    date = Column(String(32), default=lambda: datetime.utcnow().strftime("%Y-%m-%d"))
    recorded_by_name = Column(String(128), default="Salon Manager")
    notes = Column(Text, default="")
    created_at = Column(DateTime, default=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "salonId": self.salon_id,
            "branchId": self.branch_id or "",
            "title": self.title,
            "category": self.category,
            "amount": self.amount,
            "paymentMethod": self.payment_method,
            "date": self.date,
            "recordedByName": self.recorded_by_name,
            "notes": self.notes,
            "createdAt": self.created_at.isoformat() if self.created_at else None,
        }

class InventoryLedgerModel(Base):
    __tablename__ = "inventory_ledger"

    id = Column(String(64), primary_key=True, default=lambda: f"ledg_{uuid.uuid4().hex[:12]}")
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    item_id = Column(String(64), ForeignKey("inventory.id", ondelete="CASCADE"), nullable=False)
    item_name = Column(String(128), nullable=False)
    change_qty = Column(Integer, nullable=False) # e.g. -2 for sale, +10 for restock, +2 for refund restock
    previous_stock = Column(Integer, default=0)
    new_stock = Column(Integer, default=0)
    reason = Column(String(128), default="sale") # 'sale', 'restock', 'refund_restock', 'adjustment', 'damage'
    performed_by = Column(String(128), default="POS System")
    created_at = Column(DateTime, default=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "salonId": self.salon_id,
            "itemId": self.item_id,
            "itemName": self.item_name,
            "changeQty": self.change_qty,
            "previousStock": self.previous_stock,
            "newStock": self.new_stock,
            "reason": self.reason,
            "performedBy": self.performed_by,
            "createdAt": self.created_at.isoformat() if self.created_at else None,
        }

class PaymentModel(Base):
    __tablename__ = "payments"
    __table_args__ = (
        UniqueConstraint("salon_id", "provider_ref_id", name="uq_payments_salon_ref"),
    )

    id = Column(String(64), primary_key=True, default=lambda: f"pay_{uuid.uuid4().hex[:12]}")
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    invoice_id = Column(String(64), ForeignKey("invoices.id", ondelete="CASCADE"), nullable=False, index=True)
    amount = Column(Float, nullable=False, default=0.0)
    currency = Column(String(10), default="INR")
    method = Column(String(32), nullable=False, default="CASH")  # 'CASH', 'UPI'
    status = Column(String(32), default="pending")  # 'pending', 'completed', 'failed', 'refunded'
    provider_ref_id = Column(String(255), nullable=True)  # Unique transaction reference (BC-TXN-...)
    verification_method = Column(String(64), default="manual_receptionist_verification")
    verified_by_user_id = Column(String(64), nullable=True)
    verified_by_name = Column(String(128), nullable=True)
    amount_received = Column(Float, default=0.0)
    change_given = Column(Float, default=0.0)
    upi_vpa_snapshot = Column(String(128), nullable=True)
    upi_payee_name_snapshot = Column(String(128), nullable=True)
    upi_uri_snapshot = Column(Text, nullable=True)
    notes = Column(Text, nullable=True)
    audit_metadata_json = Column(Text, default="{}")
    created_at = Column(DateTime, default=datetime.utcnow)
    confirmed_at = Column(DateTime, nullable=True)

    def to_dict(self):
        audit_data = {}
        try:
            audit_data = json.loads(self.audit_metadata_json) if self.audit_metadata_json else {}
        except Exception:
            audit_data = {}
        return {
            "id": self.id,
            "salonId": self.salon_id,
            "invoiceId": self.invoice_id,
            "amount": self.amount,
            "currency": self.currency,
            "method": self.method,
            "paymentMethod": self.method,
            "status": self.status,
            "paymentStatus": self.status,
            "transactionReference": self.provider_ref_id,
            "providerRefId": self.provider_ref_id,
            "verificationMethod": self.verification_method,
            "verifiedByUserId": self.verified_by_user_id,
            "verifiedByName": self.verified_by_name,
            "amountReceived": self.amount_received,
            "changeGiven": self.change_given,
            "upiVpaSnapshot": self.upi_vpa_snapshot,
            "upiPayeeNameSnapshot": self.upi_payee_name_snapshot,
            "upiUriSnapshot": self.upi_uri_snapshot,
            "notes": self.notes,
            "auditMetadata": audit_data,
            "createdAt": self.created_at.isoformat() if self.created_at else None,
            "confirmedAt": self.confirmed_at.isoformat() if self.confirmed_at else None,
        }


class WalletTransactionModel(Base):
    __tablename__ = "wallet_transactions"
    __table_args__ = (
        UniqueConstraint("salon_id", "idempotency_key", name="uq_wallet_txn_salon_idempotency"),
    )

    id = Column(String(64), primary_key=True, default=lambda: f"wtxn_{uuid.uuid4().hex[:12]}")
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    customer_id = Column(String(64), ForeignKey("customers.id", ondelete="CASCADE"), nullable=False, index=True)
    invoice_id = Column(String(64), nullable=True, index=True)
    txn_type = Column(String(32), nullable=False)  # 'topup', 'debit', 'refund_credit'
    amount = Column(Float, nullable=False)
    balance_before = Column(Float, nullable=False, default=0.0)
    balance_after = Column(Float, nullable=False, default=0.0)
    idempotency_key = Column(String(128), nullable=True, index=True)
    performed_by_user_id = Column(String(64), nullable=True)
    performed_by_name = Column(String(128), default="System")
    notes = Column(Text, default="")
    created_at = Column(DateTime, default=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "salonId": self.salon_id,
            "customerId": self.customer_id,
            "invoiceId": self.invoice_id,
            "txnType": self.txn_type,
            "amount": self.amount,
            "balanceBefore": self.balance_before,
            "balanceAfter": self.balance_after,
            "idempotencyKey": self.idempotency_key,
            "performedByUserId": self.performed_by_user_id,
            "performedByName": self.performed_by_name,
            "notes": self.notes,
            "createdAt": self.created_at.isoformat() if self.created_at else None,
        }


class RefundModel(Base):
    __tablename__ = "refunds"
    __table_args__ = (
        UniqueConstraint("salon_id", "idempotency_key", name="uq_refunds_salon_idempotency"),
    )

    id = Column(String(64), primary_key=True, default=lambda: f"ref_{uuid.uuid4().hex[:12]}")
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    invoice_id = Column(String(64), ForeignKey("invoices.id", ondelete="CASCADE"), nullable=False, index=True)
    amount = Column(Float, nullable=False)
    reason = Column(Text, default="")
    restock_inventory = Column(Boolean, default=True)
    restocked_items_json = Column(Text, default="[]")
    tender_breakdown_json = Column(Text, default="{}")
    idempotency_key = Column(String(128), nullable=True, index=True)
    performed_by_user_id = Column(String(64), nullable=True)
    performed_by_name = Column(String(128), default="Salon Manager")
    created_at = Column(DateTime, default=datetime.utcnow)

    def to_dict(self):
        restocked = []
        tenders = {}
        try:
            restocked = json.loads(self.restocked_items_json) if self.restocked_items_json else []
        except Exception:
            restocked = []
        try:
            tenders = json.loads(self.tender_breakdown_json) if self.tender_breakdown_json else {}
        except Exception:
            tenders = {}
        return {
            "id": self.id,
            "salonId": self.salon_id,
            "invoiceId": self.invoice_id,
            "amount": self.amount,
            "reason": self.reason,
            "restockInventory": self.restock_inventory,
            "restockedItems": restocked,
            "tenderBreakdown": tenders,
            "idempotencyKey": self.idempotency_key,
            "performedByUserId": self.performed_by_user_id,
            "performedByName": self.performed_by_name,
            "createdAt": self.created_at.isoformat() if self.created_at else None,
        }


# ============================================================================
# Dual WhatsApp Business API Models (RUVEXI Official + Per-Salon Tenant)
# ============================================================================

class WhatsAppConnectionModel(Base):
    """Per-tenant Meta WhatsApp Business Cloud API connection (never stores RUVEXI official creds)."""
    __tablename__ = "whatsapp_connections"

    id = Column(String(64), primary_key=True, default=lambda: f"waconn_{uuid.uuid4().hex[:12]}")
    tenant_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, unique=True, index=True)
    waba_id = Column(String(128), nullable=True, index=True)
    phone_number_id = Column(String(128), nullable=True, index=True)
    display_phone_number = Column(String(32), nullable=True)
    verified_name = Column(String(128), nullable=True)
    quality_rating = Column(String(32), default="GREEN")
    encrypted_access_token = Column(Text, nullable=True)
    connection_status = Column(String(32), default="not_connected")  # not_connected, connected, expired, error, disconnected
    connected_at = Column(DateTime, nullable=True)
    token_expiry = Column(DateTime, nullable=True)
    token_validation_status = Column(String(32), default="unverified")  # valid, expired, invalid, unverified
    webhook_subscription_status = Column(String(32), default="not_subscribed")  # subscribed, not_subscribed, failed
    last_verified_at = Column(DateTime, nullable=True)
    error_message = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    def to_dict(self):
        from .security import decrypt_secret
        raw = decrypt_secret(self.encrypted_access_token) if self.encrypted_access_token else ""
        masked = None
        if raw:
            masked = "••••••••" if len(raw) <= 10 else f"{raw[:4]}••••••••{raw[-4:]}"
        return {
            "id": self.id,
            "tenantId": self.tenant_id,
            "wabaId": self.waba_id,
            "phoneNumberId": self.phone_number_id,
            "displayPhoneNumber": self.display_phone_number,
            "verifiedName": self.verified_name,
            "qualityRating": self.quality_rating or "GREEN",
            "maskedToken": masked,
            "connectionStatus": self.connection_status or "not_connected",
            "connectedAt": self.connected_at.isoformat() if self.connected_at else None,
            "tokenExpiry": self.token_expiry.isoformat() if self.token_expiry else None,
            "tokenValidationStatus": self.token_validation_status or "unverified",
            "webhookSubscriptionStatus": self.webhook_subscription_status or "not_subscribed",
            "lastVerifiedAt": self.last_verified_at.isoformat() if self.last_verified_at else None,
            "errorMessage": self.error_message,
            "createdAt": self.created_at.isoformat() if self.created_at else None,
            "updatedAt": self.updated_at.isoformat() if self.updated_at else None,
        }


class WhatsAppMessageLogModel(Base):
    """Unified delivery & retry queue log strictly partitioned by channel_type ('RUVEXI' vs 'SALON')."""
    __tablename__ = "whatsapp_message_logs"
    __table_args__ = (
        Index("ix_wml_tenant_channel", "tenant_id", "channel_type"),
        Index("ix_wml_retry_queue", "delivery_status", "next_retry_at"),
    )

    id = Column(String(64), primary_key=True, default=lambda: f"wlog_{uuid.uuid4().hex[:12]}")
    tenant_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=True, index=True)
    channel_type = Column(String(16), nullable=False, index=True)  # 'RUVEXI' or 'SALON'
    recipient_number = Column(String(32), nullable=False, index=True)
    customer_name = Column(String(128), nullable=True)
    message_type = Column(String(64), nullable=False, index=True)  # e.g. OWNER_REPORT, BOOKING_CONFIRMATION, etc.
    template_name = Column(String(128), nullable=True)
    meta_message_id = Column(String(128), nullable=True, index=True)
    delivery_status = Column(String(32), default="queued", index=True)  # queued, sent, delivered, read, failed, dead_letter
    failure_reason = Column(Text, nullable=True)
    idempotency_key = Column(String(160), nullable=True, unique=True, index=True)
    retry_count = Column(Integer, default=0)
    max_retries = Column(Integer, default=3)
    next_retry_at = Column(DateTime, nullable=True)
    payload_json = Column(Text, default="{}")
    sent_at = Column(DateTime, nullable=True)
    delivered_at = Column(DateTime, nullable=True)
    read_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "tenantId": self.tenant_id,
            "channelType": self.channel_type,
            "recipientNumber": self.recipient_number,
            "customerName": self.customer_name,
            "messageType": self.message_type,
            "templateName": self.template_name,
            "metaMessageId": self.meta_message_id,
            "deliveryStatus": self.delivery_status,
            "failureReason": self.failure_reason,
            "idempotencyKey": self.idempotency_key,
            "retryCount": self.retry_count or 0,
            "maxRetries": self.max_retries or 3,
            "nextRetryAt": self.next_retry_at.isoformat() if self.next_retry_at else None,
            "sentAt": self.sent_at.isoformat() if self.sent_at else None,
            "deliveredAt": self.delivered_at.isoformat() if self.delivered_at else None,
            "readAt": self.read_at.isoformat() if self.read_at else None,
            "createdAt": self.created_at.isoformat() if self.created_at else None,
            "updatedAt": self.updated_at.isoformat() if self.updated_at else None,
        }


class WhatsAppNotificationPreferenceModel(Base):
    """Independent notification preferences for Salon Owners (RUVEXI channel) & Salon Customers (SALON channel)."""
    __tablename__ = "whatsapp_notification_preferences"
    __table_args__ = (
        UniqueConstraint("tenant_id", "channel_type", "notification_type", "recipient_phone", name="uq_wnp_tenant_ch_type_phone"),
    )

    id = Column(String(64), primary_key=True, default=lambda: f"wnp_{uuid.uuid4().hex[:12]}")
    tenant_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    owner_id = Column(String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    channel_type = Column(String(16), default="RUVEXI")  # 'RUVEXI' (owner insights) or 'SALON' (customer automation)
    recipient_phone = Column(String(32), default="")  # Empty string = default/primary owner or global salon rule
    notification_type = Column(String(64), nullable=False)  # daily_report, weekly_report, monthly_report, revenue_alert, low_stock_alert, subscription_alert, booking_confirmation, etc.
    is_enabled = Column(Boolean, default=True)
    delivery_frequency = Column(String(32), default="daily")  # realtime, daily, weekly, monthly
    preferred_delivery_time = Column(String(16), default="09:00")  # HH:MM (IST)
    opted_in = Column(Boolean, default=True)
    last_dispatched_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "tenantId": self.tenant_id,
            "ownerId": self.owner_id,
            "channelType": self.channel_type,
            "recipientPhone": self.recipient_phone,
            "notificationType": self.notification_type,
            "isEnabled": bool(self.is_enabled),
            "deliveryFrequency": self.delivery_frequency,
            "preferredDeliveryTime": self.preferred_delivery_time,
            "optedIn": bool(self.opted_in),
            "lastDispatchedAt": self.last_dispatched_at.isoformat() if self.last_dispatched_at else None,
            "createdAt": self.created_at.isoformat() if self.created_at else None,
            "updatedAt": self.updated_at.isoformat() if self.updated_at else None,
        }


class WhatsAppTemplateModel(Base):
    """Meta WhatsApp template registry for both centrally managed RUVEXI templates and per-salon templates."""
    __tablename__ = "whatsapp_templates"
    __table_args__ = (
        Index("ix_wtpl_tenant_channel", "tenant_id", "channel_type"),
    )

    id = Column(String(64), primary_key=True, default=lambda: f"wtpl_{uuid.uuid4().hex[:12]}")
    tenant_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=True, index=True)
    template_name = Column(String(128), nullable=False)
    language = Column(String(32), default="en_US")
    category = Column(String(32), default="UTILITY")  # UTILITY, MARKETING, AUTHENTICATION
    approval_status = Column(String(32), default="PENDING")  # APPROVED, PENDING, REJECTED, PAUSED, SANDBOX_PREVIEW
    channel_type = Column(String(16), nullable=False, default="SALON")  # 'RUVEXI' or 'SALON'
    body_preview = Column(Text, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "tenantId": self.tenant_id,
            "name": self.template_name,
            "templateName": self.template_name,
            "language": self.language,
            "category": self.category,
            "status": self.approval_status,
            "approvalStatus": self.approval_status,
            "channelType": self.channel_type,
            "description": self.body_preview,
            "createdAt": self.created_at.isoformat() if self.created_at else None,
            "updatedAt": self.updated_at.isoformat() if self.updated_at else None,
        }


class WhatsAppWebhookEventModel(Base):
    """Deduplicated Meta webhook event log mapped strictly to resolved RUVEXI or SALON channel."""
    __tablename__ = "whatsapp_webhook_events"

    id = Column(String(64), primary_key=True, default=lambda: f"whevt_{uuid.uuid4().hex[:12]}")
    tenant_id = Column(String(64), ForeignKey("salons.id", ondelete="SET NULL"), nullable=True, index=True)
    channel_type = Column(String(16), nullable=False, default="UNKNOWN")  # RUVEXI, SALON, UNKNOWN
    event_id = Column(String(160), nullable=False, unique=True, index=True)
    event_type = Column(String(64), nullable=False)  # status_update, inbound_message, opt_out, template_status
    processing_status = Column(String(32), default="received")  # received, processed, ignored, failed
    raw_payload = Column(Text, default="{}")
    error_message = Column(Text, nullable=True)
    received_at = Column(DateTime, default=datetime.utcnow)
    processed_at = Column(DateTime, nullable=True)

    def to_dict(self):
        return {
            "id": self.id,
            "tenantId": self.tenant_id,
            "channelType": self.channel_type,
            "eventId": self.event_id,
            "eventType": self.event_type,
            "processingStatus": self.processing_status,
            "errorMessage": self.error_message,
            "receivedAt": self.received_at.isoformat() if self.received_at else None,
            "processedAt": self.processed_at.isoformat() if self.processed_at else None,
        }


class WhatsAppAuditLogModel(Base):
    """Security & compliance audit trail for WhatsApp connections, token changes, and channel dispatches."""
    __tablename__ = "whatsapp_audit_logs"

    id = Column(String(64), primary_key=True, default=lambda: f"waud_{uuid.uuid4().hex[:12]}")
    tenant_id = Column(String(64), nullable=True, index=True)
    actor_user_id = Column(String(64), nullable=True)
    channel_type = Column(String(16), nullable=False)
    action = Column(String(64), nullable=False)
    details = Column(Text, default="")
    created_at = Column(DateTime, default=datetime.utcnow)


# ============================================================================
# S2-01 AI Foundation Models (Usage, Cost, Quotas & Security Audit)
# ============================================================================

class AIUsageRecordModel(Base):
    """Tenant-scoped AI usage, token accounting, and cost tracking record."""
    __tablename__ = "ai_usage_records"
    __table_args__ = (
        Index("ix_ai_usage_tenant_created", "tenant_id", "created_at"),
        Index("ix_ai_usage_tenant_user_created", "tenant_id", "user_id", "created_at"),
    )

    id = Column(String(64), primary_key=True, default=lambda: f"aiu_{uuid.uuid4().hex[:12]}")
    tenant_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    branch_id = Column(String(64), nullable=True, index=True)
    feature = Column(String(64), nullable=False, index=True)
    prompt_id = Column(String(64), nullable=False, default="")
    prompt_version = Column(String(32), nullable=False, default="")
    provider = Column(String(32), nullable=False, default="")
    model = Column(String(128), nullable=False, default="")
    input_tokens = Column(Integer, nullable=False, default=0)
    output_tokens = Column(Integer, nullable=False, default=0)
    estimated_cost = Column(Float, nullable=True)  # None when pricing is unknown
    pricing_known = Column(Boolean, nullable=False, default=False)
    duration_ms = Column(Integer, nullable=False, default=0)
    success = Column(Boolean, nullable=False, default=False)
    failure_category = Column(String(64), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)

    def to_dict(self):
        return {
            "id": self.id,
            "tenantId": self.tenant_id,
            "userId": self.user_id,
            "branchId": self.branch_id,
            "feature": self.feature,
            "promptId": self.prompt_id,
            "promptVersion": self.prompt_version,
            "provider": self.provider,
            "model": self.model,
            "inputTokens": self.input_tokens,
            "outputTokens": self.output_tokens,
            "estimatedCost": self.estimated_cost,
            "pricingKnown": self.pricing_known,
            "durationMs": self.duration_ms,
            "success": self.success,
            "failureCategory": self.failure_category,
            "createdAt": self.created_at.isoformat() if self.created_at else None,
        }


class AIAuditLogModel(Base):
    """Security audit log for AI events. Never stores raw prompts, responses, or secrets."""
    __tablename__ = "ai_audit_logs"
    __table_args__ = (
        Index("ix_ai_audit_tenant_created", "tenant_id", "created_at"),
    )

    id = Column(String(64), primary_key=True, default=lambda: f"aia_{uuid.uuid4().hex[:12]}")
    tenant_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=True, index=True)
    user_id = Column(String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    feature = Column(String(64), nullable=True)
    event_type = Column(String(64), nullable=False, index=True)
    provider = Column(String(32), nullable=True)
    model = Column(String(128), nullable=True)
    outcome = Column(String(32), nullable=False)
    detail_code = Column(String(64), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)

    def to_dict(self):
        return {
            "id": self.id,
            "tenantId": self.tenant_id,
            "userId": self.user_id,
            "feature": self.feature,
            "eventType": self.event_type,
            "provider": self.provider,
            "model": self.model,
            "outcome": self.outcome,
            "detailCode": self.detail_code,
            "createdAt": self.created_at.isoformat() if self.created_at else None,
        }


# ============================================================================
# S2-07 AI Receptionist Models (Settings, Conversations, Messages & Action Audits)
# ============================================================================

class AIReceptionistSettingsModel(Base):
    """Per-salon configuration for customer-facing AI Receptionist (WhatsApp & Webchat)."""
    __tablename__ = "ai_receptionist_settings"

    id = Column(String(64), primary_key=True, default=lambda: f"rcpset_{uuid.uuid4().hex[:12]}")
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, unique=True, index=True)
    enabled = Column(Boolean, nullable=False, default=True)
    webchat_enabled = Column(Boolean, nullable=False, default=True)
    whatsapp_enabled = Column(Boolean, nullable=False, default=True)
    handoff_enabled = Column(Boolean, nullable=False, default=True)
    auto_create_customer = Column(Boolean, nullable=False, default=True)
    welcome_message = Column(Text, nullable=False, default="Welcome! How can I help you with our services or booking an appointment today?")
    booking_policies = Column(Text, nullable=False, default="Please arrive 10 minutes before your appointment. Cancellations or reschedules require salon confirmation.")
    faq_json = Column(Text, nullable=False, default="[]")
    handoff_notification_channel = Column(String(32), nullable=False, default="inbox")
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "salonId": self.salon_id,
            "enabled": self.enabled,
            "webchatEnabled": self.webchat_enabled,
            "whatsappEnabled": self.whatsapp_enabled,
            "handoffEnabled": self.handoff_enabled,
            "autoCreateCustomer": self.auto_create_customer,
            "welcomeMessage": self.welcome_message,
            "bookingPolicies": self.booking_policies,
            "faqJson": self.faq_json,
            "handoffNotificationChannel": self.handoff_notification_channel,
            "createdAt": self.created_at.isoformat() if self.created_at else None,
            "updatedAt": self.updated_at.isoformat() if self.updated_at else None,
        }


class AIReceptionistConversationModel(Base):
    """Durable tenant- and customer-scoped AI Receptionist conversation with booking & handoff state."""
    __tablename__ = "ai_receptionist_conversations"
    __table_args__ = (
        Index("ix_rcp_conv_salon_updated", "salon_id", "updated_at"),
        Index("ix_rcp_conv_salon_channel_ext", "salon_id", "channel", "external_user_id"),
    )

    id = Column(String(64), primary_key=True, default=lambda: f"rcp_{uuid.uuid4().hex[:14]}")
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    branch_id = Column(String(64), nullable=True, index=True)
    channel = Column(String(24), nullable=False, index=True)  # 'whatsapp' or 'webchat'
    channel_account_id = Column(String(128), nullable=False, default="")
    external_user_id = Column(String(128), nullable=False, index=True)
    customer_id = Column(String(64), ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, index=True)
    customer_name = Column(String(255), nullable=True)
    identity_verified = Column(Boolean, nullable=False, default=False)
    verified_method = Column(String(32), nullable=True)  # 'whatsapp_sender', 'webchat_otp'
    verified_at = Column(DateTime, nullable=True)
    verification_expires_at = Column(DateTime, nullable=True)
    verified_phone = Column(String(32), nullable=True)
    state = Column(String(48), nullable=False, default="COLLECTING_DETAILS")
    booking_draft_json = Column(Text, nullable=False, default="{}")
    control_mode = Column(String(16), nullable=False, default="ai")  # 'ai', 'human', 'closed'
    handoff_reason = Column(String(255), nullable=True)
    assigned_staff_id = Column(String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    handoff_at = Column(DateTime, nullable=True)
    unread_count = Column(Integer, nullable=False, default=0)
    last_message_preview = Column(String(255), nullable=False, default="")
    last_message_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "salonId": self.salon_id,
            "branchId": self.branch_id,
            "channel": self.channel,
            "channelAccountId": self.channel_account_id,
            "customerId": self.customer_id,
            "customerName": self.customer_name or "Guest Visitor",
            "identityVerified": self.identity_verified,
            "state": self.state,
            "controlMode": self.control_mode,
            "handoffReason": self.handoff_reason,
            "assignedStaffId": self.assigned_staff_id,
            "handoffAt": self.handoff_at.isoformat() if self.handoff_at else None,
            "unreadCount": self.unread_count,
            "lastMessagePreview": self.last_message_preview,
            "lastMessageAt": self.last_message_at.isoformat() if self.last_message_at else None,
            "createdAt": self.created_at.isoformat() if self.created_at else None,
            "updatedAt": self.updated_at.isoformat() if self.updated_at else None,
        }


class AIReceptionistMessageModel(Base):
    """Durable message history for AI Receptionist conversations with channel idempotency."""
    __tablename__ = "ai_receptionist_messages"
    __table_args__ = (
        Index("ix_rcp_msg_conv_created", "conversation_id", "created_at"),
        UniqueConstraint("salon_id", "external_message_id", name="uq_rcp_msg_salon_ext"),
    )

    id = Column(String(64), primary_key=True, default=lambda: f"rmsg_{uuid.uuid4().hex[:14]}")
    conversation_id = Column(String(64), ForeignKey("ai_receptionist_conversations.id", ondelete="CASCADE"), nullable=False, index=True)
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    sender_type = Column(String(16), nullable=False)  # 'customer', 'ai', 'staff', 'system'
    sender_id = Column(String(64), nullable=True)
    content = Column(Text, nullable=False)
    external_message_id = Column(String(160), nullable=True, index=True)
    metadata_json = Column(Text, nullable=False, default="{}")
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "conversationId": self.conversation_id,
            "salonId": self.salon_id,
            "senderType": self.sender_type,
            "senderId": self.sender_id,
            "content": self.content,
            "externalMessageId": self.external_message_id,
            "createdAt": self.created_at.isoformat() if self.created_at else None,
        }


class AIReceptionistActionAuditModel(Base):
    """Idempotent audit trail for AI Receptionist appointment mutations & handoff transitions."""
    __tablename__ = "ai_receptionist_action_audits"
    __table_args__ = (
        Index("ix_rcp_act_salon_created", "salon_id", "created_at"),
    )

    id = Column(String(64), primary_key=True, default=lambda: f"ract_{uuid.uuid4().hex[:14]}")
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    conversation_id = Column(String(64), ForeignKey("ai_receptionist_conversations.id", ondelete="CASCADE"), nullable=False, index=True)
    action_type = Column(String(48), nullable=False)
    idempotency_key = Column(String(160), nullable=False, unique=True)
    actor_type = Column(String(16), nullable=False)  # 'customer' or 'staff'
    actor_id = Column(String(64), nullable=True)
    target_appointment_id = Column(String(64), nullable=True, index=True)
    status = Column(String(24), nullable=False, default="succeeded")
    details_json = Column(Text, nullable=False, default="{}")
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


# ============================================================================
# S2-08 AI Automated Marketing Campaigns Models
# ============================================================================

class MarketingCampaignOfferModel(Base):
    """Owner-approved salon offer/promotion entity. AI cannot create or activate offers."""
    __tablename__ = "marketing_campaign_offers"
    __table_args__ = (
        Index("ix_mkt_offer_salon_active", "salon_id", "is_active"),
    )

    id = Column(String(64), primary_key=True, default=lambda: f"mktofr_{uuid.uuid4().hex[:12]}")
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    branch_id = Column(String(64), nullable=True, index=True)
    name = Column(String(160), nullable=False)
    offer_type = Column(String(32), nullable=False, default="percentage_discount")  # percentage_discount, flat_discount, bundle, seasonal_promo
    discount_value = Column(Float, nullable=False, default=0.0)
    applicable_service_ids_json = Column(Text, nullable=False, default="[]")
    valid_from = Column(DateTime, nullable=True)
    valid_until = Column(DateTime, nullable=True)
    usage_limit = Column(Integer, nullable=True)
    is_active = Column(Boolean, nullable=False, default=True)
    approved_by_user_id = Column(String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    approved_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "salonId": self.salon_id,
            "branchId": self.branch_id,
            "name": self.name,
            "offerType": self.offer_type,
            "discountValue": self.discount_value,
            "applicableServiceIds": json.loads(self.applicable_service_ids_json or "[]"),
            "validFrom": self.valid_from.isoformat() if self.valid_from else None,
            "validUntil": self.valid_until.isoformat() if self.valid_until else None,
            "usageLimit": self.usage_limit,
            "isActive": self.is_active,
            "approvedByUserId": self.approved_by_user_id,
            "approvedAt": self.approved_at.isoformat() if self.approved_at else None,
        }


class MarketingConsentRecordModel(Base):
    """Authoritative per-customer, per-channel marketing consent & withdrawal record (no implicit consent)."""
    __tablename__ = "marketing_consent_records"
    __table_args__ = (
        UniqueConstraint("salon_id", "customer_id", "channel", "consent_category", name="uq_mkt_consent_cust_ch_cat"),
        Index("ix_mkt_consent_salon_status", "salon_id", "consent_status"),
    )

    id = Column(String(64), primary_key=True, default=lambda: f"mktcns_{uuid.uuid4().hex[:12]}")
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    customer_id = Column(String(64), ForeignKey("customers.id", ondelete="CASCADE"), nullable=False, index=True)
    channel = Column(String(24), nullable=False, default="whatsapp")
    consent_category = Column(String(48), nullable=False, default="promotional")
    consent_status = Column(String(24), nullable=False, default="withdrawn")  # granted, withdrawn
    consent_source = Column(String(64), nullable=False, default="manual_entry")
    consent_scope = Column(String(128), nullable=False, default="salon_marketing")
    evidence_ref = Column(String(255), nullable=True)
    consented_at = Column(DateTime, nullable=True)
    withdrawn_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "salonId": self.salon_id,
            "customerId": self.customer_id,
            "channel": self.channel,
            "consentCategory": self.consent_category,
            "consentStatus": self.consent_status,
            "consentSource": self.consent_source,
            "consentScope": self.consent_scope,
            "evidenceRef": self.evidence_ref,
            "consentedAt": self.consented_at.isoformat() if self.consented_at else None,
            "withdrawnAt": self.withdrawn_at.isoformat() if self.withdrawn_at else None,
        }


class MarketingCampaignModel(Base):
    """Tenant- and branch-scoped AI marketing campaign with approval hash binding and schedule controls."""
    __tablename__ = "marketing_campaigns"
    __table_args__ = (
        Index("ix_mkt_camp_salon_status", "salon_id", "status"),
        Index("ix_mkt_camp_sched_status", "status", "scheduled_at"),
    )

    id = Column(String(64), primary_key=True, default=lambda: f"cmp_{uuid.uuid4().hex[:14]}")
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    branch_id = Column(String(64), nullable=True, index=True)
    created_by_user_id = Column(String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    name = Column(String(200), nullable=False)
    category = Column(String(48), nullable=False, default="reengagement")  # reengagement, birthday, new_service, loyal, seasonal, service_specific, custom
    objective = Column(Text, nullable=False, default="")
    channel = Column(String(24), nullable=False, default="whatsapp")
    status = Column(String(32), nullable=False, default="DRAFT")  # DRAFT, AUDIENCE_READY, CONTENT_READY, PENDING_APPROVAL, APPROVED, SCHEDULED, QUEUED, SENDING, PAUSED, COMPLETED, CANCELLED, FAILED, PARTIALLY_COMPLETED
    audience_filter_json = Column(Text, nullable=False, default="{}")
    audience_summary_json = Column(Text, nullable=False, default="{}")
    title = Column(String(200), nullable=False, default="")
    message_body = Column(Text, nullable=False, default="")
    cta_text = Column(String(120), nullable=False, default="")
    language = Column(String(32), nullable=False, default="en_US")
    template_id = Column(String(64), ForeignKey("whatsapp_templates.id", ondelete="SET NULL"), nullable=True)
    template_params_json = Column(Text, nullable=False, default="[]")
    offer_id = Column(String(64), ForeignKey("marketing_campaign_offers.id", ondelete="SET NULL"), nullable=True)
    version = Column(Integer, nullable=False, default=1)
    approval_hash = Column(String(128), nullable=True)
    approved_by_user_id = Column(String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    approved_at = Column(DateTime, nullable=True)
    scheduled_at = Column(DateTime, nullable=True)
    started_at = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True)
    quiet_hours_start = Column(Integer, nullable=False, default=21)  # 21:00 local
    quiet_hours_end = Column(Integer, nullable=False, default=9)     # 09:00 local
    daily_cap_per_customer = Column(Integer, nullable=False, default=1)
    weekly_cap_per_customer = Column(Integer, nullable=False, default=2)
    monthly_cap_per_customer = Column(Integer, nullable=False, default=4)
    min_interval_days = Column(Integer, nullable=False, default=3)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "salonId": self.salon_id,
            "branchId": self.branch_id,
            "createdByUserId": self.created_by_user_id,
            "name": self.name,
            "category": self.category,
            "objective": self.objective,
            "channel": self.channel,
            "status": self.status,
            "audienceFilter": json.loads(self.audience_filter_json or "{}"),
            "audienceSummary": json.loads(self.audience_summary_json or "{}"),
            "title": self.title,
            "messageBody": self.message_body,
            "ctaText": self.cta_text,
            "language": self.language,
            "templateId": self.template_id,
            "templateParams": json.loads(self.template_params_json or "[]"),
            "offerId": self.offer_id,
            "version": self.version,
            "approvalHash": self.approval_hash,
            "approvedByUserId": self.approved_by_user_id,
            "approvedAt": self.approved_at.isoformat() if self.approved_at else None,
            "scheduledAt": self.scheduled_at.isoformat() if self.scheduled_at else None,
            "startedAt": self.started_at.isoformat() if self.started_at else None,
            "completedAt": self.completed_at.isoformat() if self.completed_at else None,
            "createdAt": self.created_at.isoformat() if self.created_at else None,
            "updatedAt": self.updated_at.isoformat() if self.updated_at else None,
        }


class MarketingCampaignRecipientModel(Base):
    """Transactional outbox & per-recipient delivery/attribution record."""
    __tablename__ = "marketing_campaign_recipients"
    __table_args__ = (
        UniqueConstraint("campaign_id", "customer_id", name="uq_mkt_rcp_camp_cust"),
        Index("ix_mkt_rcp_salon_cust_sent", "salon_id", "customer_id", "sent_at"),
        Index("ix_mkt_rcp_meta_msg", "meta_message_id"),
    )

    id = Column(String(64), primary_key=True, default=lambda: f"cmpr_{uuid.uuid4().hex[:14]}")
    campaign_id = Column(String(64), ForeignKey("marketing_campaigns.id", ondelete="CASCADE"), nullable=False, index=True)
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    branch_id = Column(String(64), nullable=True, index=True)
    customer_id = Column(String(64), ForeignKey("customers.id", ondelete="CASCADE"), nullable=False, index=True)
    idempotency_key = Column(String(180), nullable=False, unique=True)
    status = Column(String(32), nullable=False, default="pending")  # pending, queued, accepted, sent, delivered, read, failed, suppressed, cancelled_opt_out
    suppression_reason = Column(String(128), nullable=True)
    whatsapp_log_id = Column(String(64), ForeignKey("whatsapp_message_logs.id", ondelete="SET NULL"), nullable=True)
    meta_message_id = Column(String(128), nullable=True)
    failure_reason = Column(Text, nullable=True)
    sent_at = Column(DateTime, nullable=True)
    delivered_at = Column(DateTime, nullable=True)
    read_at = Column(DateTime, nullable=True)
    conversion_invoice_id = Column(String(64), nullable=True)
    attributed_revenue = Column(Float, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)


class MarketingCampaignEventModel(Base):
    """Immutable audit log of campaign approvals, invalidations, opt-outs, and execution lifecycle."""
    __tablename__ = "marketing_campaign_events"
    __table_args__ = (
        Index("ix_mkt_evt_salon_created", "salon_id", "created_at"),
    )

    id = Column(String(64), primary_key=True, default=lambda: f"cmpe_{uuid.uuid4().hex[:14]}")
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    campaign_id = Column(String(64), ForeignKey("marketing_campaigns.id", ondelete="CASCADE"), nullable=True, index=True)
    customer_id = Column(String(64), ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, index=True)
    actor_user_id = Column(String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    event_type = Column(String(64), nullable=False)
    details_json = Column(Text, nullable=False, default="{}")
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class MembershipPlanModel(Base):
    """Configurable salon membership / VIP subscription plans."""
    __tablename__ = "membership_plans"

    id = Column(String(64), primary_key=True, default=lambda: f"mpn_{uuid.uuid4().hex[:12]}")
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    branch_id = Column(String(64), default="")
    name = Column(String(128), nullable=False)
    tier_code = Column(String(64), nullable=False, default="Gold Member")
    description = Column(Text, default="")
    price = Column(Float, nullable=False, default=0.0)
    duration_days = Column(Integer, nullable=False, default=365)
    discount_percent = Column(Float, nullable=False, default=10.0)
    points_multiplier = Column(Float, nullable=False, default=1.0)
    perks_json = Column(Text, default="[]")
    all_branches = Column(Boolean, nullable=False, default=True)
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    def to_dict(self):
        try:
            perks = json.loads(self.perks_json) if self.perks_json else []
        except Exception:
            perks = []
        return {
            "id": self.id,
            "salonId": self.salon_id,
            "branchId": self.branch_id or "",
            "name": self.name,
            "tierCode": self.tier_code,
            "description": self.description or "",
            "price": float(self.price or 0.0),
            "durationDays": int(self.duration_days or 365),
            "discountPercent": float(self.discount_percent or 0.0),
            "pointsMultiplier": float(self.points_multiplier or 1.0),
            "perks": perks if isinstance(perks, list) else [],
            "allBranches": bool(self.all_branches),
            "isActive": bool(self.is_active),
            "createdAt": self.created_at.isoformat() if self.created_at else None,
        }


class CustomerMembershipModel(Base):
    """Tracks individual customer membership enrollments, validity, and billing linkage."""
    __tablename__ = "customer_memberships"
    __table_args__ = (
        Index("ix_cmem_salon_cust", "salon_id", "customer_id"),
    )

    id = Column(String(64), primary_key=True, default=lambda: f"cmem_{uuid.uuid4().hex[:12]}")
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    branch_id = Column(String(64), default="")
    customer_id = Column(String(64), ForeignKey("customers.id", ondelete="CASCADE"), nullable=False, index=True)
    plan_id = Column(String(64), ForeignKey("membership_plans.id", ondelete="SET NULL"), nullable=True)
    plan_name = Column(String(128), nullable=False)
    tier_code = Column(String(64), nullable=False, default="Gold Member")
    discount_percent = Column(Float, nullable=False, default=10.0)
    points_multiplier = Column(Float, nullable=False, default=1.0)
    status = Column(String(32), nullable=False, default="active")
    starts_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    expires_at = Column(DateTime, nullable=True)
    amount_paid = Column(Float, nullable=False, default=0.0)
    payment_method = Column(String(32), default="UPI")
    invoice_id = Column(String(64), nullable=True)
    notes = Column(Text, default="")
    created_by_user_id = Column(String(64), nullable=True)
    created_by_name = Column(String(128), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "salonId": self.salon_id,
            "branchId": self.branch_id or "",
            "customerId": self.customer_id,
            "planId": self.plan_id,
            "planName": self.plan_name,
            "tierCode": self.tier_code,
            "discountPercent": float(self.discount_percent or 0.0),
            "pointsMultiplier": float(self.points_multiplier or 1.0),
            "status": self.status,
            "startsAt": self.starts_at.isoformat() if self.starts_at else None,
            "expiresAt": self.expires_at.isoformat() if self.expires_at else None,
            "amountPaid": float(self.amount_paid or 0.0),
            "paymentMethod": self.payment_method or "UPI",
            "invoiceId": self.invoice_id,
            "notes": self.notes or "",
            "createdByName": self.created_by_name,
            "createdAt": self.created_at.isoformat() if self.created_at else None,
        }


class LoyaltyConfigModel(Base):
    """Per-salon Loyalty Card program rules & branding configuration."""
    __tablename__ = "loyalty_configs"

    id = Column(String(64), primary_key=True, default=lambda: f"lcfg_{uuid.uuid4().hex[:12]}")
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, unique=True, index=True)
    is_enabled = Column(Boolean, nullable=False, default=True)
    card_title = Column(String(128), nullable=False, default="Privilege Loyalty Card")
    earn_rate_percent = Column(Float, nullable=False, default=5.0)
    point_value_inr = Column(Float, nullable=False, default=1.0)
    min_redeem_points = Column(Integer, nullable=False, default=100)
    max_redeem_percent = Column(Float, nullable=False, default=50.0)
    stamp_target = Column(Integer, nullable=False, default=10)
    stamp_reward_title = Column(String(160), nullable=False, default="Complimentary Signature Service")
    welcome_bonus_points = Column(Integer, nullable=False, default=50)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "salonId": self.salon_id,
            "isEnabled": bool(self.is_enabled),
            "cardTitle": self.card_title or "Privilege Loyalty Card",
            "earnRatePercent": float(self.earn_rate_percent if self.earn_rate_percent is not None else 5.0),
            "pointValueInr": float(self.point_value_inr if self.point_value_inr is not None else 1.0),
            "minRedeemPoints": int(self.min_redeem_points if self.min_redeem_points is not None else 100),
            "maxRedeemPercent": float(self.max_redeem_percent if self.max_redeem_percent is not None else 50.0),
            "stampTarget": int(self.stamp_target or 10),
            "stampRewardTitle": self.stamp_reward_title or "Complimentary Signature Service",
            "welcomeBonusPoints": int(self.welcome_bonus_points if self.welcome_bonus_points is not None else 50),
            "updatedAt": self.updated_at.isoformat() if self.updated_at else None,
        }


class LoyaltyTransactionModel(Base):
    """Immutable audit ledger of loyalty point and visit stamp movements."""
    __tablename__ = "loyalty_transactions"
    __table_args__ = (
        Index("ix_ltx_salon_cust_created", "salon_id", "customer_id", "created_at"),
    )

    id = Column(String(64), primary_key=True, default=lambda: f"ltx_{uuid.uuid4().hex[:14]}")
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    branch_id = Column(String(64), default="")
    customer_id = Column(String(64), ForeignKey("customers.id", ondelete="CASCADE"), nullable=False, index=True)
    invoice_id = Column(String(64), nullable=True, index=True)
    txn_type = Column(String(32), nullable=False)
    points_delta = Column(Integer, nullable=False, default=0)
    stamps_delta = Column(Integer, nullable=False, default=0)
    balance_after = Column(Integer, nullable=False, default=0)
    description = Column(String(255), default="")
    performed_by_user_id = Column(String(64), nullable=True)
    performed_by_name = Column(String(128), default="POS System")
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "salonId": self.salon_id,
            "branchId": self.branch_id or "",
            "customerId": self.customer_id,
            "invoiceId": self.invoice_id,
            "txnType": self.txn_type,
            "pointsDelta": int(self.points_delta or 0),
            "stampsDelta": int(self.stamps_delta or 0),
            "balanceAfter": int(self.balance_after or 0),
            "description": self.description or "",
            "performedByName": self.performed_by_name or "POS System",
            "createdAt": self.created_at.isoformat() if self.created_at else None,
        }


class StaffAttendanceLogModel(Base):
    """Daily staff attendance / muster roll log supporting shift tracking and manual marks."""
    __tablename__ = "staff_attendance_logs"
    __table_args__ = (
        UniqueConstraint("salon_id", "staff_id", "work_date", name="uq_staff_attendance_day"),
        Index("ix_att_salon_date", "salon_id", "work_date"),
    )

    id = Column(String(64), primary_key=True, default=lambda: f"att_{uuid.uuid4().hex[:14]}")
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    branch_id = Column(String(64), default="")
    staff_id = Column(String(64), ForeignKey("staff.id", ondelete="CASCADE"), nullable=False, index=True)
    staff_name = Column(String(128), nullable=False)
    work_date = Column(String(16), nullable=False, index=True)
    status = Column(String(24), nullable=False, default="present")
    clock_in_at = Column(String(32), default="")
    clock_out_at = Column(String(32), default="")
    hours_worked = Column(Float, default=0.0)
    notes = Column(Text, default="")
    marked_by_user_id = Column(String(64), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "salonId": self.salon_id,
            "branchId": self.branch_id or "",
            "staffId": self.staff_id,
            "staffName": self.staff_name,
            "workDate": self.work_date,
            "status": self.status,
            "clockInAt": self.clock_in_at or "",
            "clockOutAt": self.clock_out_at or "",
            "hoursWorked": float(self.hours_worked or 0.0),
            "notes": self.notes or "",
            "createdAt": self.created_at.isoformat() if self.created_at else None,
        }


class StaffPayoutModel(Base):
    """Staff salary, commission, tips, bonus, advance/deduction, and payout settlement record."""
    __tablename__ = "staff_payouts"
    __table_args__ = (
        Index("ix_payr_salon_month", "salon_id", "period_month"),
    )

    id = Column(String(64), primary_key=True, default=lambda: f"payr_{uuid.uuid4().hex[:12]}")
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    branch_id = Column(String(64), default="")
    staff_id = Column(String(64), ForeignKey("staff.id", ondelete="CASCADE"), nullable=False, index=True)
    staff_name = Column(String(128), nullable=False)
    period_month = Column(String(16), nullable=False, index=True)
    period_start = Column(String(16), nullable=False)
    period_end = Column(String(16), nullable=False)
    days_worked = Column(Float, default=0.0)
    base_salary_amount = Column(Float, default=0.0)
    sales_revenue = Column(Float, default=0.0)
    commission_rate = Column(Float, default=0.0)
    commission_amount = Column(Float, default=0.0)
    tips_amount = Column(Float, default=0.0)
    bonus_amount = Column(Float, default=0.0)
    deduction_amount = Column(Float, default=0.0)
    advance_amount = Column(Float, default=0.0)
    net_payable = Column(Float, default=0.0)
    paid_amount = Column(Float, default=0.0)
    status = Column(String(24), nullable=False, default="paid")
    payment_method = Column(String(32), default="Bank Transfer")
    payment_reference = Column(String(128), default="")
    paid_at = Column(DateTime, nullable=True)
    expense_id = Column(String(64), nullable=True)
    notes = Column(Text, default="")
    created_by_user_id = Column(String(64), nullable=True)
    created_by_name = Column(String(128), default="Salon Manager")
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "salonId": self.salon_id,
            "branchId": self.branch_id or "",
            "staffId": self.staff_id,
            "staffName": self.staff_name,
            "periodMonth": self.period_month,
            "periodStart": self.period_start,
            "periodEnd": self.period_end,
            "daysWorked": float(self.days_worked or 0.0),
            "baseSalaryAmount": float(self.base_salary_amount or 0.0),
            "salesRevenue": float(self.sales_revenue or 0.0),
            "commissionRate": float(self.commission_rate or 0.0),
            "commissionAmount": float(self.commission_amount or 0.0),
            "tipsAmount": float(self.tips_amount or 0.0),
            "bonusAmount": float(self.bonus_amount or 0.0),
            "deductionAmount": float(self.deduction_amount or 0.0),
            "advanceAmount": float(self.advance_amount or 0.0),
            "netPayable": float(self.net_payable or 0.0),
            "paidAmount": float(self.paid_amount or 0.0),
            "status": self.status,
            "paymentMethod": self.payment_method or "Bank Transfer",
            "paymentReference": self.payment_reference or "",
            "paidAt": self.paid_at.isoformat() if self.paid_at else None,
            "expenseId": self.expense_id,
            "notes": self.notes or "",
            "createdByName": self.created_by_name or "Salon Manager",
            "createdAt": self.created_at.isoformat() if self.created_at else None,
        }


class StaffLocationLogModel(Base):
    """Audit trail of staff geofence check-in, out-of-bounds exit, re-entry, check-out, and billing block events."""
    __tablename__ = "staff_location_logs"
    __table_args__ = (
        Index("ix_stfloc_salon_created", "salon_id", "created_at"),
    )

    id = Column(String(64), primary_key=True, default=lambda: f"sloc_{uuid.uuid4().hex[:14]}")
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    branch_id = Column(String(64), default="")
    staff_id = Column(String(64), ForeignKey("staff.id", ondelete="CASCADE"), nullable=False, index=True)
    staff_name = Column(String(128), nullable=False)
    event_type = Column(String(32), nullable=False)  # check_in | out_of_bounds | re_entered | check_out | billing_blocked
    latitude = Column(Float, nullable=True)
    longitude = Column(Float, nullable=True)
    distance_meters = Column(Float, nullable=True)
    radius_meters = Column(Integer, nullable=True)
    accuracy_meters = Column(Float, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    def to_dict(self):
        ist_dt = self.created_at + timedelta(hours=5, minutes=30) if self.created_at else None
        return {
            "id": self.id,
            "salonId": self.salon_id,
            "branchId": self.branch_id or "",
            "staffId": self.staff_id,
            "staffName": self.staff_name,
            "eventType": self.event_type,
            "latitude": self.latitude,
            "longitude": self.longitude,
            "distanceMeters": round(float(self.distance_meters), 1) if self.distance_meters is not None else None,
            "radiusMeters": self.radius_meters,
            "accuracyMeters": round(float(self.accuracy_meters), 1) if self.accuracy_meters is not None else None,
            "createdAt": self.created_at.isoformat() if self.created_at else None,
            "timeLabel": ist_dt.strftime("%I:%M %p") if ist_dt else "",
        }


from .models_consultant import (  # noqa: E402,F401
    AnalysisHistoryModel,
    BarberReportModel,
    ConsultantUserProfileModel,
    FacialAnalysisModel,
    GeneratedPreviewModel,
    HairAnalysisModel,
    HairstyleCatalogueModel,
    HairstyleCustomisationModel,
    HairstyleRecommendationModel,
    SavedHairstyleModel,
    UserPreferenceModel,
)
from .models_coupons import CustomerCouponModel  # noqa: E402,F401





