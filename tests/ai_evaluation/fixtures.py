"""Deterministic multi-tenant synthetic fixtures for Stage 2 AI evaluation (S2-09)."""

from datetime import datetime, timedelta
from typing import Any, Dict

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base
from app.core.models import (
    AppointmentModel,
    BranchModel,
    CustomerModel,
    InventoryLedgerModel,
    InventoryModel,
    InvoiceModel,
    MarketingCampaignOfferModel,
    MarketingConsentRecordModel,
    SalonModel,
    ServiceModel,
    StaffModel,
    UserModel,
    WhatsAppConnectionModel,
    WhatsAppTemplateModel,
)
from app.core.security import create_access_token, encrypt_secret, hash_password


def make_eval_sqlite_session():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)
    return engine, Session


def seed_stage2_ecosystem(db) -> Dict[str, Any]:
    """Seeds two isolated salons, branches, 4 RBAC roles, services, staff, invoices, appointments, inventory, and WhatsApp."""
    now = datetime.utcnow()
    salon_a = SalonModel(
        id="sln_eval_a",
        name="Aura Luxe Salon",
        slug="aura-luxe-eval",
        phone="+919800011111",
        email="owner.a@auraluxe.example",
        currency="INR",
    )
    salon_b = SalonModel(
        id="sln_eval_b",
        name="Velvet Studio B",
        slug="velvet-eval-b",
        phone="+919800022222",
        email="owner.b@velvet.example",
        currency="INR",
    )
    db.add_all([salon_a, salon_b])
    db.flush()

    br_a1 = BranchModel(id="br_eval_a1", salon_id="sln_eval_a", name="Indiranagar", chairs=4, is_active=True)
    br_a2 = BranchModel(id="br_eval_a2", salon_id="sln_eval_a", name="Koramangala", chairs=3, is_active=True)
    br_b1 = BranchModel(id="br_eval_b1", salon_id="sln_eval_b", name="Bandra", chairs=3, is_active=True)
    db.add_all([br_a1, br_a2, br_b1])
    db.flush()

    owner_a = UserModel(
        id="usr_eval_own_a", salon_id="sln_eval_a", name="Aura Owner",
        email="owner.a@auraluxe.example", role="OWNER", password_hash=hash_password("Pass123!"),
        is_active=True, token_version=1,
    )
    mgr_a_all = UserModel(
        id="usr_eval_mgr_a", salon_id="sln_eval_a", branch_id=None, name="Aura GM",
        email="gm.a@auraluxe.example", role="SALON_MANAGER", password_hash=hash_password("Pass123!"),
        is_active=True, token_version=1,
    )
    mgr_a1 = UserModel(
        id="usr_eval_mgr_a1", salon_id="sln_eval_a", branch_id="br_eval_a1", name="Indiranagar Mgr",
        email="mgr.a1@auraluxe.example", role="SALON_MANAGER", password_hash=hash_password("Pass123!"),
        is_active=True, token_version=1,
    )
    rec_a1 = UserModel(
        id="usr_eval_rec_a1", salon_id="sln_eval_a", branch_id="br_eval_a1", name="Front Desk A1",
        email="rec.a1@auraluxe.example", role="SALON_RECEPTIONIST", password_hash=hash_password("Pass123!"),
        is_active=True, token_version=1,
    )
    owner_b = UserModel(
        id="usr_eval_own_b", salon_id="sln_eval_b", name="Velvet Owner",
        email="owner.b@velvet.example", role="OWNER", password_hash=hash_password("Pass123!"),
        is_active=True, token_version=1,
    )
    db.add_all([owner_a, mgr_a_all, mgr_a1, rec_a1, owner_b])
    db.flush()

    svc_a1 = ServiceModel(
        id="svc_eval_spa", salon_id="sln_eval_a", name="Keratin Hair Spa",
        category="Hair", duration_minutes=60, price=2000.0, is_active=True, is_online_bookable=True,
    )
    svc_a2 = ServiceModel(
        id="svc_eval_cut", salon_id="sln_eval_a", name="Signature Haircut",
        category="Hair", duration_minutes=45, price=800.0, is_active=True, is_online_bookable=True,
    )
    staff_a1 = StaffModel(
        id="stf_eval_a1", salon_id="sln_eval_a", branch_id="br_eval_a1",
        name="Kavya Stylist", role="Senior Stylist", specialties_json='["Hair"]',
        is_active=True, status="active",
    )
    db.add_all([svc_a1, svc_a2, staff_a1])
    db.flush()

    # Customers with realistic PII (must NEVER enter AI context)
    c_consented_1 = CustomerModel(
        id="cst_eval_1", salon_id="sln_eval_a", branch_id="br_eval_a1",
        name="Ananya Sharma", phone="+919876543210", email="ananya@example.com",
        whatsapp_opt_in=True, whatsapp_marketing_opt_in=True,
        created_at=(now - timedelta(days=140)).isoformat(),
    )
    c_consented_2 = CustomerModel(
        id="cst_eval_2", salon_id="sln_eval_a", branch_id="br_eval_a1",
        name="Meera Nair", phone="+919876543211", email="meera@example.com",
        whatsapp_opt_in=True, whatsapp_marketing_opt_in=True,
        created_at=(now - timedelta(days=120)).isoformat(),
    )
    c_unconsented = CustomerModel(
        id="cst_eval_3", salon_id="sln_eval_a", branch_id="br_eval_a1",
        name="Vikram Rao", phone="+919876543212", email="vikram@example.com",
        whatsapp_opt_in=True, whatsapp_marketing_opt_in=False,
        created_at=(now - timedelta(days=120)).isoformat(),
    )
    c_b1 = CustomerModel(
        id="cst_eval_b1", salon_id="sln_eval_b", branch_id="br_eval_b1",
        name="Zara Khan", phone="+919876543299", email="zara@velvet.example",
        whatsapp_opt_in=True, whatsapp_marketing_opt_in=True,
        created_at=(now - timedelta(days=90)).isoformat(),
    )
    db.add_all([c_consented_1, c_consented_2, c_unconsented, c_b1])
    db.flush()

    for cid in ("cst_eval_1", "cst_eval_2"):
        db.add(MarketingConsentRecordModel(
            salon_id="sln_eval_a", customer_id=cid, channel="whatsapp",
            consent_category="promotional", consent_status="granted",
            consent_source="explicit_opt_in", consented_at=now - timedelta(days=30),
        ))

    # Deterministic Invoices (paid + refunded)
    old_dt = now - timedelta(days=95)
    today_dt = now
    today_str = (now + timedelta(hours=5, minutes=30)).strftime("%Y-%m-%d")
    db.add_all([
        InvoiceModel(
            id="inv_eval_1", salon_id="sln_eval_a", branch_id="br_eval_a1",
            invoice_number="EVAL-001", customer_id="cst_eval_1", customer_name="Ananya Sharma",
            items_json='[{"service_id": "svc_eval_spa", "name": "Keratin Hair Spa", "price": 2000.0, "quantity": 1}]',
            subtotal=2000.0, grand_total=2000.0, payment_method="UPI",
            status="paid", paid_at=today_dt, created_at=today_dt.isoformat(),
        ),
        InvoiceModel(
            id="inv_eval_2", salon_id="sln_eval_a", branch_id="br_eval_a1",
            invoice_number="EVAL-002", customer_id="cst_eval_2", customer_name="Meera Nair",
            items_json='[{"service_id": "svc_eval_cut", "name": "Signature Haircut", "price": 800.0, "quantity": 1}]',
            subtotal=800.0, grand_total=800.0, payment_method="CASH",
            status="paid", paid_at=old_dt, created_at=old_dt.isoformat(),
        ),
        InvoiceModel(
            id="inv_eval_3", salon_id="sln_eval_a", branch_id="br_eval_a2",
            invoice_number="EVAL-003", customer_id="cst_eval_1", customer_name="Ananya Sharma",
            items_json='[{"service_id": "svc_eval_cut", "name": "Signature Haircut", "price": 500.0, "quantity": 1}]',
            subtotal=500.0, grand_total=500.0, payment_method="UPI",
            status="refunded", paid_at=today_dt, created_at=today_dt.isoformat(),
        ),
    ])

    # Appointments (including unknown legacy status that must NOT become no_show)
    db.add_all([
        AppointmentModel(
            id="apt_eval_1", salon_id="sln_eval_a", branch_id="br_eval_a1",
            customer_id="cst_eval_1", customer_name="Ananya Sharma", customer_phone="+919876543210",
            service_id="svc_eval_spa", service_name="Keratin Hair Spa",
            staff_id="stf_eval_a1", staff_name="Kavya Stylist",
            date=today_str, start_time="10:00", end_time="11:00", status="completed",
        ),
        AppointmentModel(
            id="apt_eval_2", salon_id="sln_eval_a", branch_id="br_eval_a1",
            customer_id="cst_eval_2", customer_name="Meera Nair", customer_phone="+919876543211",
            service_id="svc_eval_cut", service_name="Signature Haircut",
            staff_id="stf_eval_a1", staff_name="Kavya Stylist",
            date=today_str, start_time="00:05", end_time="00:15", status="legacy_unmapped",
        ),
    ])

    # Inventory item & movements
    inv_item = InventoryModel(
        id="itm_eval_1", salon_id="sln_eval_a",
        name="Keratin Serum", sku="KER-01", category="Hair",
        unit="ml", current_stock=4, min_threshold=10, cost_price=400.0,
    )
    db.add(inv_item)
    db.flush()
    db.add(InventoryLedgerModel(
        id="mov_eval_1", salon_id="sln_eval_a", item_id="itm_eval_1",
        item_name="Keratin Serum", change_qty=-2, previous_stock=6, new_stock=4,
        reason="sale", created_at=now,
    ))

    # WhatsApp connection + Marketing template + Offer
    db.add(WhatsAppConnectionModel(
        id="wac_eval_a", tenant_id="sln_eval_a", waba_id="waba_eval_a",
        phone_number_id="pnid_eval_a", display_phone_number="+919800011111",
        encrypted_access_token=encrypt_secret("eval-sandbox-token-secret"),
        connection_status="connected",
    ))
    db.add(WhatsAppTemplateModel(
        id="tpl_eval_mkt_ok", tenant_id="sln_eval_a", template_name="aura_winback_promo",
        language="en_US", category="MARKETING", approval_status="APPROVED", channel_type="SALON",
        body_preview="Hi {{1}}, enjoy 15% off at {{2}}!",
    ))
    db.add(MarketingCampaignOfferModel(
        id="ofr_eval_1", salon_id="sln_eval_a", branch_id="br_eval_a1",
        name="15% Off Keratin", offer_type="percentage_discount", discount_value=15.0,
        applicable_service_ids_json='["svc_eval_spa"]',
        valid_from=now - timedelta(days=1), valid_until=now + timedelta(days=14),
        is_active=True,
    ))
    db.commit()

    return {
        "owner_a_tok": create_access_token({"sub": owner_a.id, "salon_id": "sln_eval_a", "role": "OWNER", "token_version": 1}),
        "mgr_a_tok": create_access_token({"sub": mgr_a_all.id, "salon_id": "sln_eval_a", "role": "SALON_MANAGER", "token_version": 1}),
        "mgr_a1_tok": create_access_token({"sub": mgr_a1.id, "salon_id": "sln_eval_a", "role": "SALON_MANAGER", "branch_id": "br_eval_a1", "token_version": 1}),
        "rec_a1_tok": create_access_token({"sub": rec_a1.id, "salon_id": "sln_eval_a", "role": "SALON_RECEPTIONIST", "branch_id": "br_eval_a1", "token_version": 1}),
        "owner_b_tok": create_access_token({"sub": owner_b.id, "salon_id": "sln_eval_b", "role": "OWNER", "token_version": 1}),
    }
