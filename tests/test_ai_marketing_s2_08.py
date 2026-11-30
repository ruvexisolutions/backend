"""S2-08 AI Automated Marketing Campaigns targeted security, consent, approval, execution & analytics tests."""

import asyncio
import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.database import Base, get_db  # noqa: E402
from app.core.models import (  # noqa: E402
    BranchModel,
    CustomerModel,
    InvoiceModel,
    MarketingCampaignModel,
    MarketingCampaignOfferModel,
    MarketingCampaignRecipientModel,
    SalonModel,
    ServiceModel,
    UserModel,
    WhatsAppConnectionModel,
    WhatsAppMessageLogModel,
    WhatsAppTemplateModel,
)
from app.core.security import create_access_token, encrypt_secret, hash_password  # noqa: E402
from app.main import app  # noqa: E402
from app.services.ai_marketing.analytics import compute_campaign_analytics  # noqa: E402
from app.services.ai_marketing.campaign_executor import (  # noqa: E402
    _acquire_campaign_lock,
    _release_campaign_lock,
    execute_campaign,
)
from app.services.ai_marketing.consent import (  # noqa: E402
    grant_marketing_consent,
    has_explicit_marketing_consent,
    withdraw_marketing_consent,
)
from app.services.ai_marketing.content_generator import generate_campaign_content  # noqa: E402
from app.services.ai_marketing.schemas import MarketingContentAIOutput  # noqa: E402
from app.services.whatsapp.webhook_service import whatsapp_webhook_service  # noqa: E402


def _make_sqlite_session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)
    return engine, Session


def _seed_marketing_salons(db):
    now = datetime.utcnow()
    salon_a = SalonModel(
        id="sln_mkt_a", name="Luxe Marketing A", slug="luxe-mkt-a",
        phone="+919876511111", email="ownera@luxe.com", currency="INR",
    )
    salon_b = SalonModel(
        id="sln_mkt_b", name="Velvet Marketing B", slug="velvet-mkt-b",
        phone="+919876522222", email="ownerb@velvet.com", currency="INR",
    )
    db.add_all([salon_a, salon_b])
    db.flush()

    br_a1 = BranchModel(id="br_mkt_a1", salon_id="sln_mkt_a", name="MG Road", chairs=4, is_active=True)
    br_a2 = BranchModel(id="br_mkt_a2", salon_id="sln_mkt_a", name="Indiranagar", chairs=4, is_active=True)
    db.add_all([br_a1, br_a2])
    db.flush()

    owner_a = UserModel(
        id="usr_mkt_own_a", salon_id="sln_mkt_a", name="Owner A",
        email="ownera@luxe.com", role="OWNER", password_hash=hash_password("Pass123!"),
        is_active=True, token_version=1,
    )
    mgr_a1 = UserModel(
        id="usr_mkt_mgr_a1", salon_id="sln_mkt_a", branch_id="br_mkt_a1", name="Manager A1",
        email="mgra1@luxe.com", role="SALON_MANAGER", password_hash=hash_password("Pass123!"),
        is_active=True, token_version=1,
    )
    rec_a1 = UserModel(
        id="usr_mkt_rec_a1", salon_id="sln_mkt_a", branch_id="br_mkt_a1", name="Reception A1",
        email="reca1@luxe.com", role="SALON_RECEPTIONIST", password_hash=hash_password("Pass123!"),
        is_active=True, token_version=1,
    )
    owner_b = UserModel(
        id="usr_mkt_own_b", salon_id="sln_mkt_b", name="Owner B",
        email="ownerb@velvet.com", role="OWNER", password_hash=hash_password("Pass123!"),
        is_active=True, token_version=1,
    )
    db.add_all([owner_a, mgr_a1, rec_a1, owner_b])
    db.flush()

    svc_a = ServiceModel(
        id="svc_mkt_spa", salon_id="sln_mkt_a", name="Keratin Hair Spa",
        category="Hair", duration_minutes=60, price=2000.0, is_active=True,
    )
    # 1. Consented inactive customer (100 days ago) in br_mkt_a1
    c_inact = CustomerModel(
        id="cst_mkt_1", salon_id="sln_mkt_a", branch_id="br_mkt_a1",
        name="Priya Consented", phone="+919988770011", email="priya@example.com",
        birthday=now.strftime("%Y-%m-%d"), whatsapp_opt_in=True, whatsapp_marketing_opt_in=True,
        created_at=(now - timedelta(days=150)).isoformat(),
    )
    # 2. Implicit-only customer (no MarketingConsentRecordModel -> MUST BE EXCLUDED!)
    c_no_consent = CustomerModel(
        id="cst_mkt_2", salon_id="sln_mkt_a", branch_id="br_mkt_a1",
        name="Rohan Unconsented", phone="+919988770022", email="rohan@example.com",
        whatsapp_opt_in=True, whatsapp_marketing_opt_in=True,
        created_at=(now - timedelta(days=150)).isoformat(),
    )
    # 3. Invalid contact customer
    c_bad_phone = CustomerModel(
        id="cst_mkt_3", salon_id="sln_mkt_a", branch_id="br_mkt_a1",
        name="Bad Phone", phone="123", created_at=(now - timedelta(days=150)).isoformat(),
    )
    # 4. Consented customer in br_mkt_a2
    c_br2 = CustomerModel(
        id="cst_mkt_4", salon_id="sln_mkt_a", branch_id="br_mkt_a2",
        name="Branch2 Consented", phone="+919988770044",
        created_at=(now - timedelta(days=150)).isoformat(),
    )
    db.add_all([svc_a, c_inact, c_no_consent, c_bad_phone, c_br2])
    db.flush()

    # Invoices (100 days ago -> INACTIVE segment)
    old_dt = now - timedelta(days=100)
    for idx, cid in enumerate(("cst_mkt_1", "cst_mkt_2", "cst_mkt_3", "cst_mkt_4"), start=1):
        db.add(InvoiceModel(
            id=f"inv_mkt_{idx}", salon_id="sln_mkt_a",
            branch_id="br_mkt_a2" if cid == "cst_mkt_4" else "br_mkt_a1",
            invoice_number=f"RVX-MKT-{idx}", customer_id=cid, customer_name="Guest",
            items_json="[]", subtotal=1000.0, grand_total=1000.0,
            payment_method="UPI", status="paid", paid_at=old_dt, created_at=old_dt.isoformat(),
        ))

    wa_a = WhatsAppConnectionModel(
        id="wac_mkt_a", tenant_id="sln_mkt_a", waba_id="waba_mkt_a", phone_number_id="pnid_mkt_a",
        encrypted_access_token=encrypt_secret("sandbox-mkt-a"), connection_status="connected",
    )
    tpl_approved = WhatsAppTemplateModel(
        id="tpl_mkt_ok", tenant_id="sln_mkt_a", template_name="ruvexi_rebooking_touchup",
        language="en_US", category="MARKETING", approval_status="APPROVED", channel_type="SALON",
    )
    tpl_pending = WhatsAppTemplateModel(
        id="tpl_mkt_pend", tenant_id="sln_mkt_a", template_name="pending_promo",
        language="en_US", category="MARKETING", approval_status="PENDING", channel_type="SALON",
    )
    tpl_utility = WhatsAppTemplateModel(
        id="tpl_mkt_util", tenant_id="sln_mkt_a", template_name="appt_utility",
        language="en_US", category="UTILITY", approval_status="APPROVED", channel_type="SALON",
    )
    offer_active = MarketingCampaignOfferModel(
        id="ofr_mkt_20", salon_id="sln_mkt_a", name="Winback 20% Off",
        offer_type="percentage_discount", discount_value=20.0,
        valid_until=now + timedelta(days=30), is_active=True, approved_by_user_id="usr_mkt_own_a",
    )
    offer_expired = MarketingCampaignOfferModel(
        id="ofr_mkt_exp", salon_id="sln_mkt_a", name="Expired Offer",
        offer_type="percentage_discount", discount_value=50.0,
        valid_until=now - timedelta(days=1), is_active=True,
    )
    db.add_all([wa_a, tpl_approved, tpl_pending, tpl_utility, offer_active, offer_expired])
    db.flush()

    grant_marketing_consent(db, salon_id="sln_mkt_a", customer_id="cst_mkt_1", consent_source="web_opt_in")
    grant_marketing_consent(db, salon_id="sln_mkt_a", customer_id="cst_mkt_4", consent_source="web_opt_in")
    db.commit()

    return {
        "owner_a_tok": create_access_token({"sub": "usr_mkt_own_a", "salon_id": "sln_mkt_a", "tok_ver": 1}),
        "mgr_a1_tok": create_access_token({"sub": "usr_mkt_mgr_a1", "salon_id": "sln_mkt_a", "tok_ver": 1}),
        "rec_a1_tok": create_access_token({"sub": "usr_mkt_rec_a1", "salon_id": "sln_mkt_a", "tok_ver": 1}),
        "owner_b_tok": create_access_token({"sub": "usr_mkt_own_b", "salon_id": "sln_mkt_b", "tok_ver": 1}),
    }


class TestAudienceConsentAndRBAC:
    def test_audience_preview_explicit_consent_branch_isolation_and_rbac(self):
        engine, Session = _make_sqlite_session()
        db = Session()
        toks = _seed_marketing_salons(db)
        db.close()

        def override_db():
            s = Session()
            try:
                yield s
            finally:
                s.close()

        app.dependency_overrides[get_db] = override_db
        try:
            with TestClient(app) as client:
                # Unauthenticated -> 401; Receptionist -> 403
                assert client.get("/api/v1/ai/marketing/campaigns").status_code == 401
                assert client.get("/api/v1/ai/marketing/campaigns", headers={"Authorization": f"Bearer {toks['rec_a1_tok']}"}).status_code == 403
                assert client.post("/api/v1/ai/marketing/campaigns", json={"name": "Hack"}, headers={"Authorization": f"Bearer {toks['rec_a1_tok']}"}).status_code == 403

                # Branch manager creates inactive-customer campaign -> scoped to br_mkt_a1
                c_res = client.post("/api/v1/ai/marketing/campaigns", json={
                    "name": "60-Day Winback",
                    "category": "reengagement",
                    "audienceFilter": {"segment": "inactive", "last_visit_operator": "greater_than_or_equal", "last_visit_days": 60},
                    "templateId": "tpl_mkt_ok",
                    "messageBody": "We miss you at Luxe!",
                }, headers={"Authorization": f"Bearer {toks['mgr_a1_tok']}"})
                assert c_res.status_code == 200
                cid = c_res.json()["id"]

                # Cross-tenant owner B cannot read or approve Salon A campaign
                assert client.get(f"/api/v1/ai/marketing/campaigns/{cid}", headers={"Authorization": f"Bearer {toks['owner_b_tok']}"}).status_code == 404

                # Audience preview excludes unconsented (cst_mkt_2), invalid contact (cst_mkt_3), and other branch (cst_mkt_4)
                prev = client.post(f"/api/v1/ai/marketing/campaigns/{cid}/preview-audience", headers={"Authorization": f"Bearer {toks['mgr_a1_tok']}"}).json()
                assert prev["summary"]["totalMatching"] == 3  # cst_mkt_1, cst_mkt_2, cst_mkt_3 in br_mkt_a1
                assert prev["summary"]["eligibleCount"] == 1  # only cst_mkt_1 has explicit consent + valid phone
                assert prev["summary"]["exclusions"]["missing_marketing_consent"] == 1
                assert prev["summary"]["exclusions"]["invalid_contact"] == 1
        finally:
            app.dependency_overrides.clear()
            engine.dispose()


class TestAIContentApprovalAndTemplates:
    def test_ai_pii_minimization_unsupported_discount_and_approval_invalidation(self):
        engine, Session = _make_sqlite_session()
        db = Session()
        toks = _seed_marketing_salons(db)
        salon = db.query(SalonModel).filter(SalonModel.id == "sln_mkt_a").first()
        owner = db.query(UserModel).filter(UserModel.id == "usr_mkt_own_a").first()
        camp = MarketingCampaignModel(
            id="cmp_ai_1", salon_id="sln_mkt_a", name="Winback", category="reengagement",
            template_id="tpl_mkt_ok", message_body="We miss you!",
        )
        db.add(camp)
        db.commit()

        # 1. Mock AI trying to invent an unsupported 40% off discount without an offer -> blocked
        bad_orch = MagicMock()
        bad_orch.generate.return_value = SimpleNamespace(
            output=MarketingContentAIOutput(title="Big Sale", message_body="Get 40% off today!", cta_text="Book").model_dump(),
            provider="gemini",
        )
        with pytest.raises(Exception) as exc_info:
            generate_campaign_content(
                db, user=owner, salon=salon, campaign=camp,
                audience_summary={"eligibleCount": 1}, offer=None, orchestrator=bad_orch,
            )
        assert getattr(exc_info.value, "status_code", None) == 400
        # Verify NO customer PII was passed in AIOrchestrator context
        passed_ctx = bad_orch.generate.call_args.kwargs["context"]
        assert "Priya" not in json.dumps(passed_ctx) and "9988770011" not in json.dumps(passed_ctx)
        db.close()

        # 2. Template & Offer checks + Approval invalidation on edit via API
        def override_db():
            s = Session()
            try:
                yield s
            finally:
                s.close()

        app.dependency_overrides[get_db] = override_db
        try:
            with TestClient(app) as client:
                # Pending or UTILITY template cannot be approved
                client.patch("/api/v1/ai/marketing/campaigns/cmp_ai_1", json={"templateId": "tpl_mkt_pend"}, headers={"Authorization": f"Bearer {toks['owner_a_tok']}"})
                assert client.post("/api/v1/ai/marketing/campaigns/cmp_ai_1/approve", headers={"Authorization": f"Bearer {toks['owner_a_tok']}"}).status_code == 400

                client.patch("/api/v1/ai/marketing/campaigns/cmp_ai_1", json={"templateId": "tpl_mkt_util"}, headers={"Authorization": f"Bearer {toks['owner_a_tok']}"})
                assert client.post("/api/v1/ai/marketing/campaigns/cmp_ai_1/approve", headers={"Authorization": f"Bearer {toks['owner_a_tok']}"}).status_code == 400

                # Valid APPROVED MARKETING template + active offer -> approves cleanly
                client.patch("/api/v1/ai/marketing/campaigns/cmp_ai_1", json={
                    "templateId": "tpl_mkt_ok", "offerId": "ofr_mkt_20", "messageBody": "Enjoy 20% off your next spa!",
                }, headers={"Authorization": f"Bearer {toks['owner_a_tok']}"})
                app_res = client.post("/api/v1/ai/marketing/campaigns/cmp_ai_1/approve", headers={"Authorization": f"Bearer {toks['owner_a_tok']}"})
                assert app_res.status_code == 200 and app_res.json()["status"] == "APPROVED"

                # Editing content invalidates approval
                upd = client.patch("/api/v1/ai/marketing/campaigns/cmp_ai_1", json={"messageBody": "Updated message"}, headers={"Authorization": f"Bearer {toks['owner_a_tok']}"})
                assert upd.json()["status"] == "DRAFT" and upd.json()["approvalHash"] is None

                # Unapproved campaign cannot execute
                sched = client.post("/api/v1/ai/marketing/campaigns/cmp_ai_1/schedule", json={"executeNow": True}, headers={"Authorization": f"Bearer {toks['owner_a_tok']}"})
                assert sched.status_code == 400
        finally:
            app.dependency_overrides.clear()
            engine.dispose()


class TestExecutionFrequencyOptOutAndAnalytics:
    def test_idempotent_execution_frequency_caps_stop_optout_webhooks_and_attribution(self):
        engine, Session = _make_sqlite_session()
        db = Session()
        toks = _seed_marketing_salons(db)

        def override_db():
            s = Session()
            try:
                yield s
            finally:
                s.close()

        app.dependency_overrides[get_db] = override_db
        try:
            with TestClient(app) as client:
                c1 = client.post("/api/v1/ai/marketing/campaigns", json={
                    "name": "Winback Run 1", "category": "reengagement",
                    "audienceFilter": {"segment": "inactive", "branch_id": "br_mkt_a1"},
                    "templateId": "tpl_mkt_ok", "messageBody": "Come back to Luxe!",
                }, headers={"Authorization": f"Bearer {toks['owner_a_tok']}"}).json()["id"]
                assert client.post(f"/api/v1/ai/marketing/campaigns/{c1}/approve", headers={"Authorization": f"Bearer {toks['owner_a_tok']}"}).status_code == 200

                # Execute campaign -> sends via Salon A's WhatsApp to cst_mkt_1 only
                camp1 = db.query(MarketingCampaignModel).filter(MarketingCampaignModel.id == c1).first()
                exec1 = asyncio.run(execute_campaign(db, campaign=camp1, actor_user_id="usr_mkt_own_a", ignore_quiet_hours=True))
                assert exec1["accepted"] == 1 and exec1["status"] == "COMPLETED"
                assert db.query(WhatsAppMessageLogModel).filter(WhatsAppMessageLogModel.tenant_id == "sln_mkt_a").count() == 1

                # Re-running same campaign does not duplicate sends
                exec_dup = asyncio.run(execute_campaign(db, campaign=camp1, actor_user_id="usr_mkt_own_a", ignore_quiet_hours=True))
                assert exec_dup["accepted"] == 0

                # Second campaign on same day is suppressed by daily frequency cap!
                c2 = client.post("/api/v1/ai/marketing/campaigns", json={
                    "name": "Winback Run 2", "category": "reengagement",
                    "audienceFilter": {"segment": "inactive", "branch_id": "br_mkt_a1"},
                    "templateId": "tpl_mkt_ok", "messageBody": "Second promo!",
                }, headers={"Authorization": f"Bearer {toks['owner_a_tok']}"}).json()["id"]
                client.post(f"/api/v1/ai/marketing/campaigns/{c2}/approve", headers={"Authorization": f"Bearer {toks['owner_a_tok']}"})
                camp2 = db.query(MarketingCampaignModel).filter(MarketingCampaignModel.id == c2).first()
                exec2 = asyncio.run(execute_campaign(db, campaign=camp2, actor_user_id="usr_mkt_own_a", ignore_quiet_hours=True))
                assert exec2["accepted"] == 0 and exec2["suppressed"] == 1

                # Webhook status update -> delivered -> read, and conversion attribution within 14d
                rcp = db.query(MarketingCampaignRecipientModel).filter(MarketingCampaignRecipientModel.campaign_id == c1).first()
                assert rcp.meta_message_id
                status_payload = json.dumps({
                    "entry": [{"id": "waba_mkt_a", "changes": [{"value": {"metadata": {"phone_number_id": "pnid_mkt_a"}, "statuses": [{"id": rcp.meta_message_id, "status": "delivered", "timestamp": "1733000000"}]}}]}]
                }).encode("utf-8")
                whatsapp_webhook_service.process_webhook_payload(db, status_payload)
                db.refresh(rcp)
                assert rcp.status == "delivered"

                # Paid invoice after send is attributed without double counting
                db.add(InvoiceModel(
                    id="inv_conv_1", salon_id="sln_mkt_a", branch_id="br_mkt_a1",
                    invoice_number="RVX-CONV-1", customer_id="cst_mkt_1", customer_name="Priya",
                    items_json="[]", subtotal=2500.0, grand_total=2500.0, payment_method="UPI",
                    status="paid", paid_at=datetime.utcnow() + timedelta(minutes=5),
                    created_at=datetime.utcnow().isoformat(),
                ))
                db.commit()
                analytics = compute_campaign_analytics(db, campaign=camp1)
                assert analytics["delivered"] == 1
                assert analytics["attribution"]["conversions"] == 1
                assert analytics["attribution"]["estimatedAttributedRevenue"] == 2500.0

                # STOP opt-out withdraws marketing consent immediately
                stop_payload = json.dumps({
                    "entry": [{"id": "waba_mkt_a", "changes": [{"value": {"metadata": {"phone_number_id": "pnid_mkt_a"}, "messages": [{"id": "wamid_stop_mkt", "from": "919988770011", "text": {"body": "STOP"}}]}}]}]
                }).encode("utf-8")
                whatsapp_webhook_service.process_webhook_payload(db, stop_payload)
                assert has_explicit_marketing_consent(db, salon_id="sln_mkt_a", customer_id="cst_mkt_1") is False

                # Pending recipient is cancelled on withdrawal
                withdraw_marketing_consent(db, salon_id="sln_mkt_a", customer_id="cst_mkt_4")
                assert has_explicit_marketing_consent(db, salon_id="sln_mkt_a", customer_id="cst_mkt_4") is False
        finally:
            app.dependency_overrides.clear()
            engine.dispose()


@pytest.mark.skipif(
    not os.getenv("TEST_REDIS_URL"),
    reason="TEST_REDIS_URL not set — skipping live Redis marketing lock test",
)
def test_s2_08_live_redis_marketing_lock(monkeypatch):
    monkeypatch.setenv("REDIS_URL", os.environ["TEST_REDIS_URL"])
    h1 = _acquire_campaign_lock("cmp_redis_test_1")
    assert h1 is not None
    h2 = _acquire_campaign_lock("cmp_redis_test_1")
    assert h2 is None
    _release_campaign_lock(h1)


@pytest.mark.skipif(
    not os.getenv("TEST_POSTGRES_URL"),
    reason="TEST_POSTGRES_URL not set — skipping live PostgreSQL test (authorized gated skip)",
)
def test_s2_08_live_postgresql_ai_marketing():
    import sqlalchemy as sa
    from alembic import command as alembic_command
    from alembic.config import Config as AlembicConfig
    from sqlalchemy.engine import make_url
    from sqlalchemy.orm import sessionmaker as pg_sessionmaker

    pg_url = os.environ["TEST_POSTGRES_URL"]
    db_name = "ruvexi_s208_mkt_test"
    root_engine = sa.create_engine(pg_url, isolation_level="AUTOCOMMIT")
    with root_engine.connect() as conn:
        conn.execute(sa.text(f"DROP DATABASE IF EXISTS {db_name}"))
        conn.execute(sa.text(f"CREATE DATABASE {db_name}"))

    test_url = make_url(pg_url).set(database=db_name)
    engine = sa.create_engine(test_url, isolation_level="SERIALIZABLE")
    try:
        cfg = AlembicConfig(str(BACKEND_DIR / "alembic.ini"))
        cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
        cfg.set_main_option("sqlalchemy.url", test_url.render_as_string(hide_password=False).replace("%", "%%"))
        alembic_command.upgrade(cfg, "head")
        alembic_command.downgrade(cfg, "0004_s2_07_ai_receptionist")
        alembic_command.upgrade(cfg, "head")

        Session = pg_sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)
        db = Session()
        try:
            _seed_marketing_salons(db)
            camp = MarketingCampaignModel(
                id="cmp_pg_1", salon_id="sln_mkt_a", branch_id="br_mkt_a1",
                name="PG Winback", category="reengagement",
                audience_filter_json=json.dumps({"segment": "inactive", "branch_id": "br_mkt_a1"}),
                template_id="tpl_mkt_ok", message_body="Welcome back to Luxe!",
            )
            db.add(camp)
            db.commit()

            from app.services.ai_marketing.approval_service import approve_campaign
            owner = db.query(UserModel).filter(UserModel.id == "usr_mkt_own_a").first()
            approve_campaign(db, campaign=camp, approver=owner)
            db.commit()

            res = asyncio.run(execute_campaign(db, campaign=camp, actor_user_id=owner.id, ignore_quiet_hours=True))
            assert res["accepted"] == 1 and res["status"] == "COMPLETED"
        finally:
            db.close()
    finally:
        engine.dispose()
        with root_engine.connect() as conn:
            conn.execute(sa.text(f"DROP DATABASE IF EXISTS {db_name}"))
        root_engine.dispose()


class TestCompleteApprovalSnapshotHardening:
    def test_approval_invalidated_by_campaign_template_offer_sender_and_schedule_mutations(self):
        engine, Session = _make_sqlite_session()
        db = Session()
        toks = _seed_marketing_salons(db)
        owner = db.query(UserModel).filter(UserModel.id == "usr_mkt_own_a").first()
        from app.core.models import MarketingCampaignOfferModel, WhatsAppConnectionModel, WhatsAppTemplateModel
        from app.services.ai_marketing.approval_service import (
            approve_campaign,
            compute_campaign_approval_hash,
        )

        sched_1 = (datetime.utcnow() + timedelta(hours=2)).replace(microsecond=0)
        sched_2 = sched_1 + timedelta(hours=1)
        offer = MarketingCampaignOfferModel(
            id="ofr_snap_1", salon_id="sln_mkt_a", branch_id="br_mkt_a1",
            name="20% Off Facial", offer_type="percentage_discount", discount_value=20.0,
            applicable_service_ids_json=json.dumps(["svc_mkt_1"]),
            valid_from=datetime.utcnow() - timedelta(days=1),
            valid_until=datetime.utcnow() + timedelta(days=7),
            is_active=True,
        )
        db.add(offer)
        db.commit()

        def override_db():
            s = Session()
            try:
                yield s
            finally:
                s.close()

        app.dependency_overrides[get_db] = override_db
        try:
            with TestClient(app) as client:
                # 1. Configure campaign + offer + schedule BEFORE approval
                c_res = client.post("/api/v1/ai/marketing/campaigns", json={
                    "name": "Snapshot Hardening",
                    "category": "reengagement",
                    "branchId": "br_mkt_a1",
                    "audienceFilter": {"segment": "inactive", "branch_id": "br_mkt_a1"},
                    "templateId": "tpl_mkt_ok",
                    "messageBody": "Enjoy 20% off your next facial!",
                    "offerId": "ofr_snap_1",
                    "scheduledAt": sched_1.isoformat(),
                }, headers={"Authorization": f"Bearer {toks['owner_a_tok']}"})
                assert c_res.status_code == 200
                cid = c_res.json()["id"]

                # Approve final configuration
                app_res = client.post(f"/api/v1/ai/marketing/campaigns/{cid}/approve", headers={"Authorization": f"Bearer {toks['owner_a_tok']}"})
                assert app_res.status_code == 200
                assert app_res.json()["status"] == "APPROVED"

                # Scheduling with the SAME scheduledAt preserves approval hash and moves to SCHEDULED
                sch_same = client.post(f"/api/v1/ai/marketing/campaigns/{cid}/schedule", json={
                    "scheduledAt": sched_1.isoformat(),
                    "executeNow": False,
                }, headers={"Authorization": f"Bearer {toks['owner_a_tok']}"})
                assert sch_same.status_code == 200
                assert sch_same.json()["campaign"]["status"] == "SCHEDULED"
                assert sch_same.json()["reapprovalRequired"] is False

                # Changing scheduledAt after approval MUST invalidate approval
                sch_diff = client.post(f"/api/v1/ai/marketing/campaigns/{cid}/schedule", json={
                    "scheduledAt": sched_2.isoformat(),
                    "executeNow": False,
                }, headers={"Authorization": f"Bearer {toks['owner_a_tok']}"})
                assert sch_diff.status_code == 200
                assert sch_diff.json()["reapprovalRequired"] is True
                assert sch_diff.json()["campaign"]["status"] == "DRAFT"

                # Re-approve with sched_2
                assert client.post(f"/api/v1/ai/marketing/campaigns/{cid}/approve", headers={"Authorization": f"Bearer {toks['owner_a_tok']}"}).status_code == 200

            # 2. Mutate individual snapshot components while keeping status=APPROVED and IDs unchanged -> must fail 409!
            camp = db.query(MarketingCampaignModel).filter(MarketingCampaignModel.id == cid).first()
            tpl = db.query(WhatsAppTemplateModel).filter(WhatsAppTemplateModel.id == "tpl_mkt_ok").first()
            conn = db.query(WhatsAppConnectionModel).filter(WhatsAppConnectionModel.tenant_id == "sln_mkt_a").first()
            ofr = db.query(MarketingCampaignOfferModel).filter(MarketingCampaignOfferModel.id == "ofr_snap_1").first()

            mutations = [
                ("version", camp, "version", 99),
                ("message_body", camp, "message_body", "Enjoy 20% off your next facial! Updated"),
                ("audience_filter_json", camp, "audience_filter_json", json.dumps({"segment": "loyal", "branch_id": "br_mkt_a1"})),
                ("scheduled_at", camp, "scheduled_at", sched_2 + timedelta(minutes=15)),
                ("daily_cap_per_customer", camp, "daily_cap_per_customer", 5),
                ("quiet_hours_start", camp, "quiet_hours_start", 23),
                ("template_name", tpl, "template_name", "luxe_winback_v2"),
                ("template_language", tpl, "language", "hi_IN"),
                ("template_body_preview", tpl, "body_preview", "New template body"),
                ("offer_discount_value", ofr, "discount_value", 35.0),
                ("offer_type", ofr, "offer_type", "flat_discount"),
                ("offer_services", ofr, "applicable_service_ids_json", json.dumps(["svc_mkt_999"])),
                ("offer_valid_until", ofr, "valid_until", datetime.utcnow() + timedelta(days=30)),
                ("sender_phone_number_id", conn, "phone_number_id", "pnid_hijacked_999"),
                ("sender_waba_id", conn, "waba_id", "waba_hijacked_999"),
            ]

            for label, obj, attr, new_val in mutations:
                approve_campaign(db, campaign=camp, approver=owner)
                db.commit()
                orig_hash = camp.approval_hash
                old_val = getattr(obj, attr)
                setattr(obj, attr, new_val)
                db.commit()

                assert compute_campaign_approval_hash(camp, db=db) != orig_hash, f"Hash did not change on {label}"
                with pytest.raises(Exception) as exc_info:
                    asyncio.run(execute_campaign(db, campaign=camp, actor_user_id=owner.id, ignore_quiet_hours=True))
                assert getattr(exc_info.value, "status_code", None) == 409, f"Expected 409 on {label}"

                # Restore original field value for next mutation check
                setattr(obj, attr, old_val)
                db.commit()
        finally:
            app.dependency_overrides.clear()
            db.close()
            engine.dispose()

    def test_multiworker_without_redis_fails_closed(self, monkeypatch):
        monkeypatch.delenv("REDIS_URL", raising=False)
        monkeypatch.setenv("WEB_CONCURRENCY", "2")
        with pytest.raises(Exception) as exc_info:
            _acquire_campaign_lock("cmp_multiworker_guard")
        assert getattr(exc_info.value, "status_code", None) == 503


@pytest.mark.skipif(
    not os.getenv("TEST_REDIS_URL"),
    reason="TEST_REDIS_URL not set — skipping live Redis lease renewal test",
)
def test_s2_08_live_redis_lease_renewal_ownership_loss_and_stale_recovery(monkeypatch):
    import time
    import redis as redis_lib

    monkeypatch.setenv("REDIS_URL", os.environ["TEST_REDIS_URL"])
    raw_client = redis_lib.Redis.from_url(
        os.environ["TEST_REDIS_URL"],
        decode_responses=True,
        protocol=2,
        lib_name=None,
        lib_version=None,
    )
    lease_key = "mkt_exec:cmp_redis_lease_test"
    raw_client.delete(lease_key)

    # 1. Long-running lease renewal + multi-worker exclusion (> original TTL 0.6s)
    lease1 = _acquire_campaign_lock("cmp_redis_lease_test", lease_ttl_seconds=0.6, renewal_interval_seconds=0.15)
    assert lease1 is not None
    try:
        assert _acquire_campaign_lock("cmp_redis_lease_test", lease_ttl_seconds=0.6, renewal_interval_seconds=0.15) is None
        time.sleep(0.9)  # Exceeds initial 0.6s TTL; must stay alive via background heartbeat!
        assert lease1.is_valid() is True
        assert raw_client.get(lease_key) == lease1.token
        assert _acquire_campaign_lock("cmp_redis_lease_test", lease_ttl_seconds=0.6, renewal_interval_seconds=0.15) is None

        # 2. Token-safe release: overwriting key with another worker's token prevents lease1 from deleting it
        raw_client.set(lease_key, "other_worker_token", px=5000)
        assert lease1.is_valid() is False
        lease1.release()
        assert raw_client.get(lease_key) == "other_worker_token"
    finally:
        raw_client.delete(lease_key)

    # 3. Ownership loss during execute_campaign stops further dispatch, and stale SENDING recovery avoids duplicates
    engine, Session = _make_sqlite_session()
    db = Session()
    try:
        _seed_marketing_salons(db)
        from app.core.models import CustomerModel, MarketingConsentRecordModel
        from app.services.ai_marketing.approval_service import approve_campaign
        from app.services.whatsapp.message_router import whatsapp_message_router

        # Add a second consented customer in br_mkt_a1
        c2 = CustomerModel(
            id="cst_mkt_extra", salon_id="sln_mkt_a", branch_id="br_mkt_a1",
            name="Meera", phone="+919988770099", total_visits=1,
            whatsapp_opt_in=True, whatsapp_marketing_opt_in=True,
        )
        db.add(c2)
        db.add(MarketingConsentRecordModel(
            salon_id="sln_mkt_a", customer_id="cst_mkt_extra", channel="whatsapp",
            consent_category="promotional", consent_status="granted",
            consent_source="test", consented_at=datetime.utcnow(),
        ))
        camp = MarketingCampaignModel(
            id="cmp_lease_loss_1", salon_id="sln_mkt_a", branch_id="br_mkt_a1",
            name="Lease Loss Recovery", category="reengagement",
            audience_filter_json=json.dumps({"branch_id": "br_mkt_a1"}),
            template_id="tpl_mkt_ok", message_body="Come back!",
        )
        db.add(camp)
        db.commit()

        owner = db.query(UserModel).filter(UserModel.id == "usr_mkt_own_a").first()
        approve_campaign(db, campaign=camp, approver=owner)
        db.commit()

        sent_phones: list[str] = []
        orig_route = whatsapp_message_router.route_and_send

        async def mock_send_and_steal_after_first(*args, **kwargs):
            sent_phones.append(kwargs["recipient_number"])
            res = await orig_route(*args, **kwargs)
            if len(sent_phones) == 1:
                # Simulate another worker stealing / key loss during 1st provider call
                raw_client.set("mkt_exec:cmp_lease_loss_1", "stolen_by_other_worker", px=5000)
            return res

        monkeypatch.setattr(whatsapp_message_router, "route_and_send", mock_send_and_steal_after_first)
        with pytest.raises(Exception) as exc_info:
            asyncio.run(execute_campaign(db, campaign=camp, actor_user_id=owner.id, ignore_quiet_hours=True))
        assert getattr(exc_info.value, "status_code", None) == 409
        assert len(sent_phones) == 1  # Stopped before 2nd recipient!
        assert camp.status == "SENDING"

        # Clear stolen lock (simulate expired lease) and recover stale SENDING campaign
        raw_client.delete("mkt_exec:cmp_lease_loss_1")
        monkeypatch.setattr(whatsapp_message_router, "route_and_send", orig_route)
        rec = asyncio.run(execute_campaign(db, campaign=camp, actor_user_id=owner.id, ignore_quiet_hours=True))
        assert rec["status"] == "COMPLETED"
        assert rec["accepted"] == 1, f"rec={rec}, rcp_statuses={[ (r.customer_id, r.status, r.suppression_reason, r.failure_reason) for r in db.query(MarketingCampaignRecipientModel).filter(MarketingCampaignRecipientModel.campaign_id == camp.id).all() ]}"
        assert db.query(WhatsAppMessageLogModel).filter(WhatsAppMessageLogModel.tenant_id == "sln_mkt_a").count() == 2
    finally:
        raw_client.delete("mkt_exec:cmp_lease_loss_1")
        raw_client.close()
        db.close()
        engine.dispose()
