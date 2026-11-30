"""S2-07 AI Receptionist targeted security, booking, WhatsApp, webchat, Redis & PG tests."""

import hashlib
import hmac
import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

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
    AIReceptionistConversationModel,
    AIReceptionistMessageModel,
    AppointmentModel,
    BranchModel,
    CustomerModel,
    OTPModel,
    SalonModel,
    ServiceModel,
    StaffModel,
    UserModel,
    WhatsAppConnectionModel,
    WhatsAppMessageLogModel,
    WhatsAppTemplateModel,
)
from app.core.security import create_access_token, encrypt_secret, hash_password  # noqa: E402
from app.main import app  # noqa: E402
from app.services.ai.schemas import AIErrorCode, AIFeature, AIProviderError  # noqa: E402
from app.services.ai.security import authorize_ai_feature  # noqa: E402
from app.services.ai_receptionist.booking_service import (  # noqa: E402
    cancel_confirmed_appointment,
    compute_available_slots,
    create_confirmed_appointment,
    reschedule_confirmed_appointment,
)
from app.services.ai_receptionist.channels.whatsapp import handle_salon_whatsapp_webhook  # noqa: E402
from app.services.ai_receptionist.conversation import (  # noqa: E402
    RedisReceptionistSessionStore,
    validate_receptionist_storage_runtime,
)
from app.services.ai_receptionist.schemas import BookingState  # noqa: E402
from app.services.ai_receptionist.security import SyntheticCustomerActor  # noqa: E402
from app.services.ai_receptionist.tool_executor import execute_receptionist_tool  # noqa: E402
from app.services.ai_receptionist.tool_registry import get_tool_spec  # noqa: E402


def _make_sqlite_session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)
    return engine, Session


def _seed_receptionist_salons(db):
    salon_a = SalonModel(
        id="sln_rcp_a", name="Luxe Salon A", slug="luxe-salon-a",
        phone="9876500001", email="ownera@luxe.com", address="MG Road, Bengaluru",
        chairs=2, currency="INR",
    )
    salon_b = SalonModel(
        id="sln_rcp_b", name="Velvet Salon B", slug="velvet-salon-b",
        phone="9876500002", email="ownerb@velvet.com", address="Indiranagar, Bengaluru",
        chairs=2, currency="INR",
    )
    db.add_all([salon_a, salon_b])
    db.flush()

    br_a1 = BranchModel(id="br_rcp_a1", salon_id="sln_rcp_a", name="MG Road Flagship", address="MG Road", chairs=2, is_active=True)
    br_a2 = BranchModel(id="br_rcp_a2", salon_id="sln_rcp_a", name="Koramangala", address="Koramangala", chairs=2, is_active=True)
    br_b1 = BranchModel(id="br_rcp_b1", salon_id="sln_rcp_b", name="Indiranagar", address="Indiranagar", chairs=2, is_active=True)
    db.add_all([br_a1, br_a2, br_b1])
    db.flush()

    owner_a = UserModel(
        id="usr_rcp_own_a", salon_id="sln_rcp_a", name="Owner A",
        email="ownera@luxe.com", role="OWNER", password_hash=hash_password("Pass123!"),
        is_active=True, token_version=1,
    )
    rec_a1 = UserModel(
        id="usr_rcp_rec_a1", salon_id="sln_rcp_a", branch_id="br_rcp_a1", name="Reception A1",
        email="reca1@luxe.com", role="SALON_RECEPTIONIST", password_hash=hash_password("Pass123!"),
        is_active=True, token_version=1,
    )
    stylist_a1 = StaffModel(
        id="stf_rcp_maya", salon_id="sln_rcp_a", branch_id="br_rcp_a1", name="Stylist Maya",
        phone="+919988770001", role="Senior Stylist", is_active=True,
        status="clocked_in", specialties_json='["Hair"]',
    )
    owner_b = UserModel(
        id="usr_rcp_own_b", salon_id="sln_rcp_b", name="Owner B",
        email="ownerb@velvet.com", role="OWNER", password_hash=hash_password("Pass123!"),
        is_active=True, token_version=1,
    )
    db.add_all([owner_a, rec_a1, stylist_a1, owner_b])
    db.flush()

    svc_a = ServiceModel(
        id="svc_rcp_cut_a", salon_id="sln_rcp_a", name="Haircut",
        category="Hair", duration_minutes=45, buffer_minutes=5, price=799.0,
        is_active=True, is_online_bookable=True,
    )
    svc_b = ServiceModel(
        id="svc_rcp_cut_b", salon_id="sln_rcp_b", name="Haircut",
        category="Hair", duration_minutes=30, buffer_minutes=5, price=1299.0,
        is_active=True, is_online_bookable=True,
    )
    cust_a = CustomerModel(
        id="cst_rcp_a", salon_id="sln_rcp_a", branch_id="br_rcp_a1",
        name="Aarav Sharma", phone="+919988776655", email="aarav@example.com",
        whatsapp_opt_in=True, created_at=datetime.utcnow().isoformat(),
    )
    wa_a = WhatsAppConnectionModel(
        id="wac_a", tenant_id="sln_rcp_a", waba_id="waba_a", phone_number_id="pnid_a",
        encrypted_access_token=encrypt_secret("sandbox-token-a"), connection_status="connected",
    )
    wa_b = WhatsAppConnectionModel(
        id="wac_b", tenant_id="sln_rcp_b", waba_id="waba_b", phone_number_id="pnid_b",
        encrypted_access_token=encrypt_secret("sandbox-token-b"), connection_status="connected",
    )
    db.add_all([svc_a, svc_b, cust_a, wa_a, wa_b])
    db.commit()

    return {
        "owner_a_tok": create_access_token({"sub": "usr_rcp_own_a", "salon_id": "sln_rcp_a", "tok_ver": 1}),
        "rec_a1_tok": create_access_token({"sub": "usr_rcp_rec_a1", "salon_id": "sln_rcp_a", "tok_ver": 1}),
        "owner_b_tok": create_access_token({"sub": "usr_rcp_own_b", "salon_id": "sln_rcp_b", "tok_ver": 1}),
    }


def _sign_meta_payload(raw_body: bytes, secret: str) -> str:
    digest = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


class TestWhatsAppReceptionist:
    def test_webhook_challenge_and_signature_verification(self, monkeypatch):
        monkeypatch.setenv("META_WEBHOOK_VERIFY_TOKEN", "ruvexi-verify-123")
        monkeypatch.setenv("META_APP_SECRET", "meta-secret-xyz")
        engine, Session = _make_sqlite_session()
        app.dependency_overrides[get_db] = lambda: (yield from [Session()])
        try:
            with TestClient(app) as client:
                ok = client.get("/api/v1/ai-receptionist/webhooks/whatsapp?hub.mode=subscribe&hub.verify_token=ruvexi-verify-123&hub.challenge=chal_99")
                assert ok.status_code == 200 and ok.text == "chal_99"
                bad = client.get("/api/v1/ai-receptionist/webhooks/whatsapp?hub.mode=subscribe&hub.verify_token=wrong&hub.challenge=chal_99")
                assert bad.status_code == 403

                body = json.dumps({"entry": []}).encode("utf-8")
                bad_sig = client.post("/api/v1/ai-receptionist/webhooks/whatsapp", content=body, headers={"X-Hub-Signature-256": "sha256=deadbeef"})
                assert bad_sig.status_code == 403
                good_sig = client.post("/api/v1/ai-receptionist/webhooks/whatsapp", content=body, headers={"X-Hub-Signature-256": _sign_meta_payload(body, "meta-secret-xyz")})
                assert good_sig.status_code == 200
        finally:
            app.dependency_overrides.clear()
            engine.dispose()

    def test_whatsapp_tenant_routing_platform_isolation_dedup_and_opt_out(self, monkeypatch):
        import asyncio
        monkeypatch.setenv("RUVEXI_PHONE_NUMBER_ID", "pnid_ruvexi_platform")
        monkeypatch.setenv("RUVEXI_WABA_ID", "waba_ruvexi_platform")
        engine, Session = _make_sqlite_session()
        db = Session()
        _seed_receptionist_salons(db)

        # 1. RUVEXI platform webhook must be ignored by customer AI Receptionist
        platform_payload = json.dumps({
            "entry": [{"id": "waba_ruvexi_platform", "changes": [{"value": {"metadata": {"phone_number_id": "pnid_ruvexi_platform"}, "messages": [{"id": "wamid_plat_1", "from": "919988776655", "text": {"body": "Hi"}}]}}]}]
        }).encode("utf-8")
        plat_res = asyncio.run(handle_salon_whatsapp_webhook(db, platform_payload))
        assert plat_res["ignored"] == 1 and plat_res["repliesSent"] == 0

        # 2. Unknown phone_number_id must not route to any salon even if body mentions Salon A
        unknown_payload = json.dumps({
            "entry": [{"id": "waba_unknown", "changes": [{"value": {"metadata": {"phone_number_id": "pnid_unknown"}, "messages": [{"id": "wamid_unk_1", "from": "919988776655", "text": {"body": "salon_id: sln_rcp_a How much is a haircut?"}}]}}]}]
        }).encode("utf-8")
        unk_res = asyncio.run(handle_salon_whatsapp_webhook(db, unknown_payload))
        assert unk_res["ignored"] == 1 and unk_res["repliesSent"] == 0

        # 3. Salon A inbound -> replies via Salon A's own WhatsApp, and duplicate wamid is deduplicated
        salon_a_payload = json.dumps({
            "entry": [{"id": "waba_a", "changes": [{"value": {"metadata": {"phone_number_id": "pnid_a"}, "messages": [{"id": "wamid_a_1", "from": "919988776655", "text": {"body": "How much is a haircut?"}}]}}]}]
        }).encode("utf-8")
        res1 = asyncio.run(handle_salon_whatsapp_webhook(db, salon_a_payload))
        assert res1["processed"] == 1 and res1["repliesSent"] == 1
        logs = db.query(WhatsAppMessageLogModel).filter(WhatsAppMessageLogModel.tenant_id == "sln_rcp_a").all()
        ai_msgs = db.query(AIReceptionistMessageModel).filter(
            AIReceptionistMessageModel.salon_id == "sln_rcp_a",
            AIReceptionistMessageModel.sender_type == "ai",
        ).all()
        assert len(logs) == 1 and len(ai_msgs) == 1 and "799" in ai_msgs[0].content
        assert db.query(WhatsAppMessageLogModel).filter(WhatsAppMessageLogModel.tenant_id == "sln_rcp_b").count() == 0

        res_dup = asyncio.run(handle_salon_whatsapp_webhook(db, salon_a_payload))
        assert res_dup["deduplicated"] == 1 and res_dup["repliesSent"] == 0

        # 4. Opt-out stops automated replies
        stop_payload = json.dumps({
            "entry": [{"id": "waba_a", "changes": [{"value": {"metadata": {"phone_number_id": "pnid_a"}, "messages": [{"id": "wamid_a_stop", "from": "919988776655", "text": {"body": "STOP"}}]}}]}]
        }).encode("utf-8")
        res_stop = asyncio.run(handle_salon_whatsapp_webhook(db, stop_payload))
        assert res_stop["repliesSent"] == 0
        cust = db.query(CustomerModel).filter(CustomerModel.id == "cst_rcp_a").first()
        assert cust.whatsapp_opt_in is False
        db.close()
        engine.dispose()


class TestWebchatBookingAndSecurity:
    def test_webchat_tenant_isolation_service_accuracy_and_confirmation_flow(self):
        engine, Session = _make_sqlite_session()
        db = Session()
        _seed_receptionist_salons(db)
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
                sess = client.post("/api/v1/ai-receptionist/webchat/session", json={"salonSlug": "luxe-salon-a", "branchId": "br_rcp_a1"}).json()
                cid, tok = sess["conversationId"], sess["sessionToken"]

                # Cross-tenant & guessed conversation ID blocked
                bad_tenant = client.post("/api/v1/ai-receptionist/webchat/message", json={
                    "salonSlug": "velvet-salon-b", "conversationId": cid, "sessionToken": tok, "message": "Hi",
                })
                assert bad_tenant.status_code == 403

                # Service price comes from backend (799 for Salon A, not 1299)
                price_res = client.post("/api/v1/ai-receptionist/webchat/message", json={
                    "salonSlug": "luxe-salon-a", "conversationId": cid, "sessionToken": tok, "message": "How much is a haircut?",
                }).json()
                assert "799" in price_res["reply"]

                # Request tomorrow 17:00 -> enters AWAITING_BOOKING_CONFIRMATION without creating appointment yet
                tomorrow = (datetime.utcnow() + timedelta(days=1)).strftime("%Y-%m-%d")
                ask_book = client.post("/api/v1/ai-receptionist/webchat/message", json={
                    "salonSlug": "luxe-salon-a", "conversationId": cid, "sessionToken": tok,
                    "message": f"Book Haircut on {tomorrow} at 5:00 pm",
                    "visitorName": "Priya", "visitorPhone": "9876543210",
                }).json()
                assert ask_book["state"] == BookingState.AWAITING_BOOKING_CONFIRMATION.value

                # Ambiguous reply must NOT book
                ambig = client.post("/api/v1/ai-receptionist/webchat/message", json={
                    "salonSlug": "luxe-salon-a", "conversationId": cid, "sessionToken": tok, "message": "maybe later",
                }).json()
                assert ambig.get("booking") is None

                # Explicit confirmation creates appointment once
                conf = client.post("/api/v1/ai-receptionist/webchat/message", json={
                    "salonSlug": "luxe-salon-a", "conversationId": cid, "sessionToken": tok,
                    "message": "Yes, confirm", "clientMessageId": "cmsg_confirm_1",
                }).json()
                assert conf["state"] == BookingState.BOOKED.value
                assert conf["booking"]["price"] == 799.0

                # Replayed clientMessageId is deduplicated
                replay = client.post("/api/v1/ai-receptionist/webchat/message", json={
                    "salonSlug": "luxe-salon-a", "conversationId": cid, "sessionToken": tok,
                    "message": "Yes, confirm", "clientMessageId": "cmsg_confirm_1",
                }).json()
                assert replay["deduplicated"] is True
        finally:
            app.dependency_overrides.clear()
            engine.dispose()

    def test_webchat_otp_verification_reschedule_cancel_and_concurrent_overbooking(self):
        engine, Session = _make_sqlite_session()
        db = Session()
        _seed_receptionist_salons(db)
        salon = db.query(SalonModel).filter(SalonModel.id == "sln_rcp_a").first()
        svc = db.query(ServiceModel).filter(ServiceModel.id == "svc_rcp_cut_a").first()
        tomorrow = (datetime.utcnow() + timedelta(days=1)).strftime("%Y-%m-%d")

        # Unverified webchat cannot lookup/reschedule/cancel existing appointments
        conv = AIReceptionistConversationModel(
            salon_id="sln_rcp_a", branch_id="br_rcp_a1", channel="webchat",
            channel_account_id="luxe-salon-a", external_user_id="hash_1",
            customer_id="cst_rcp_a", identity_verified=False,
        )
        db.add(conv)
        db.flush()

        from app.services.ai_receptionist.service import get_or_create_settings
        settings = get_or_create_settings(db, salon.id)

        unverified_lookup = execute_receptionist_tool(
            db, salon=salon, conv=conv, settings=settings, tool_name="lookup_customer_appointments"
        )
        assert unverified_lookup["requiresIdentityVerification"] is True

        # Verify via OTP bound to (salon, conv, email)
        otp_rec = OTPModel(
            email=f"rcp:sln_rcp_a:{conv.id}:aarav@example.com",
            otp_hash=hash_password("654321"),
            expires_at=datetime.utcnow() + timedelta(minutes=5),
        )
        db.add(otp_rec)
        db.commit()

        from app.services.ai_receptionist.customer_identity import verify_webchat_identity_otp
        cust = verify_webchat_identity_otp(db, salon=salon, conv=conv, email="aarav@example.com", otp="654321")
        assert cust.id == "cst_rcp_a" and conv.identity_verified is True

        # Create booking & verify second concurrent booking for the same stylist at same slot fails (409)
        booked = create_confirmed_appointment(
            db, salon=salon, conv=conv, settings=settings,
            service_id=svc.id, date_str=tomorrow, start_time="17:00",
            customer_name="Aarav Sharma", customer_phone="+919988776655",
            branch_id="br_rcp_a1", staff_id="stf_rcp_maya", idempotency_key="idem_book_1",
        )
        with pytest.raises(Exception) as exc_info:
            create_confirmed_appointment(
                db, salon=salon, conv=conv, settings=settings,
                service_id=svc.id, date_str=tomorrow, start_time="17:00",
                customer_name="Other Guest", customer_phone="+919900001111",
                branch_id="br_rcp_a1", staff_id="stf_rcp_maya", idempotency_key="idem_book_2",
            )
        assert getattr(exc_info.value, "status_code", None) == 409

        # Reschedule & Cancel
        resched = reschedule_confirmed_appointment(
            db, salon=salon, conv=conv, appointment_id=booked["appointmentId"],
            new_date=tomorrow, new_start_time="18:00", idempotency_key="idem_resched_1",
        )
        assert resched["startTime"] == "18:00"
        cancelled = cancel_confirmed_appointment(
            db, salon=salon, conv=conv, appointment_id=booked["appointmentId"], idempotency_key="idem_cancel_1",
        )
        assert cancelled["status"] == "cancelled"
        db.close()
        engine.dispose()

    def test_human_handoff_ai_pause_staff_takeover_resume_and_rbac(self):
        engine, Session = _make_sqlite_session()
        db = Session()
        toks = _seed_receptionist_salons(db)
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
                # Unauthenticated staff routes return 401
                assert client.get("/api/v1/ai-receptionist/conversations").status_code == 401

                sess = client.post("/api/v1/ai-receptionist/webchat/session", json={"salonSlug": "luxe-salon-a", "branchId": "br_rcp_a1"}).json()
                cid, tok = sess["conversationId"], sess["sessionToken"]

                # Customer requests human -> enters AWAITING_HUMAN / human mode
                handoff = client.post("/api/v1/ai-receptionist/webchat/message", json={
                    "salonSlug": "luxe-salon-a", "conversationId": cid, "sessionToken": tok,
                    "message": "I want to talk to a person",
                }).json()
                assert handoff["state"] == BookingState.AWAITING_HUMAN.value
                assert handoff["controlMode"] == "human"

                # Subsequent customer message while human mode active -> AI is suppressed
                suppressed = client.post("/api/v1/ai-receptionist/webchat/message", json={
                    "salonSlug": "luxe-salon-a", "conversationId": cid, "sessionToken": tok,
                    "message": "Are you there?",
                }).json()
                assert suppressed["aiSuppressed"] is True and suppressed["reply"] is None

                # Receptionist in Salon A branch a1 can view and resume AI, Salon B owner is blocked (404/403), Receptionist cannot update owner settings (403)
                assert client.get(f"/api/v1/ai-receptionist/conversations/{cid}", headers={"Authorization": f"Bearer {toks['rec_a1_tok']}"}).status_code == 200
                assert client.get(f"/api/v1/ai-receptionist/conversations/{cid}", headers={"Authorization": f"Bearer {toks['owner_b_tok']}"}).status_code in (403, 404)
                assert client.put("/api/v1/ai-receptionist/settings", json={"enabled": False}, headers={"Authorization": f"Bearer {toks['rec_a1_tok']}"}).status_code == 403
                assert client.put("/api/v1/ai-receptionist/settings", json={"enabled": True}, headers={"Authorization": f"Bearer {toks['owner_a_tok']}"}).status_code == 200

                resumed = client.post(f"/api/v1/ai-receptionist/conversations/{cid}/resume-ai", headers={"Authorization": f"Bearer {toks['rec_a1_tok']}"}).json()
                assert resumed["controlMode"] == "ai"
        finally:
            app.dependency_overrides.clear()
            engine.dispose()

    def test_prompt_injection_disallowed_tools_and_actor_isolation(self):
        engine, Session = _make_sqlite_session()
        db = Session()
        _seed_receptionist_salons(db)

        with pytest.raises(ValueError):
            get_tool_spec("issue_refund")
        with pytest.raises(ValueError):
            get_tool_spec("get_business_overview")

        actor = SyntheticCustomerActor(salon_id="sln_rcp_a")
        with pytest.raises(Exception) as exc_info:
            authorize_ai_feature(actor, "sln_rcp_a", AIFeature.BUSINESS_INSIGHTS, None, db)  # type: ignore[arg-type]
        assert getattr(exc_info.value, "status_code", None) == 403

        with pytest.raises(Exception) as exc_cross:
            authorize_ai_feature(actor, "sln_rcp_b", AIFeature.RECEPTIONIST, None, db)  # type: ignore[arg-type]
        assert getattr(exc_cross.value, "status_code", None) == 403

        db.close()
        engine.dispose()

    def test_multi_worker_without_redis_blocked(self, monkeypatch):
        monkeypatch.delenv("REDIS_URL", raising=False)
        monkeypatch.setenv("WEB_CONCURRENCY", "2")
        with pytest.raises(Exception) as exc_info:
            validate_receptionist_storage_runtime()
        assert getattr(exc_info.value, "status_code", None) == 503


@pytest.mark.skipif(
    not os.getenv("TEST_REDIS_URL"),
    reason="TEST_REDIS_URL not set — skipping live Redis receptionist session test",
)
def test_s2_07_live_redis_receptionist_session():
    store = RedisReceptionistSessionStore(os.environ["TEST_REDIS_URL"], ttl_seconds=60)
    store.set("sln_rcp_a:rcp_live_1", {"state": "COLLECTING_DETAILS", "branchId": "br_rcp_a1"})
    loaded = store.get("sln_rcp_a:rcp_live_1")
    assert loaded is not None and loaded["state"] == "COLLECTING_DETAILS"


@pytest.mark.skipif(
    not os.getenv("TEST_POSTGRES_URL"),
    reason="TEST_POSTGRES_URL not set — skipping live PostgreSQL test (authorized gated skip)",
)
def test_s2_07_live_postgresql_ai_receptionist():
    import sqlalchemy as sa
    from sqlalchemy.engine import make_url
    from sqlalchemy.orm import sessionmaker as pg_sessionmaker

    pg_url = os.environ["TEST_POSTGRES_URL"]
    db_name = "ruvexi_s207_rcp_test"
    root_engine = sa.create_engine(pg_url, isolation_level="AUTOCOMMIT")
    with root_engine.connect() as conn:
        conn.execute(sa.text(f"DROP DATABASE IF EXISTS {db_name}"))
        conn.execute(sa.text(f"CREATE DATABASE {db_name}"))

    test_url = make_url(pg_url).set(database=db_name)
    engine = sa.create_engine(test_url, isolation_level="SERIALIZABLE")
    try:
        from alembic import command as alembic_command
        from alembic.config import Config as AlembicConfig
        cfg = AlembicConfig(str(BACKEND_DIR / "alembic.ini"))
        cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
        cfg.set_main_option("sqlalchemy.url", test_url.render_as_string(hide_password=False).replace("%", "%%"))
        alembic_command.upgrade(cfg, "head")
        alembic_command.downgrade(cfg, "0003_s2_01_ai_foundation")
        alembic_command.upgrade(cfg, "head")

        Session = pg_sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)
        db = Session()
        try:
            _seed_receptionist_salons(db)
            salon = db.query(SalonModel).filter(SalonModel.id == "sln_rcp_a").first()
            svc = db.query(ServiceModel).filter(ServiceModel.id == "svc_rcp_cut_a").first()
            tomorrow = (datetime.utcnow() + timedelta(days=1)).strftime("%Y-%m-%d")
            slots = compute_available_slots(db, salon=salon, service=svc, date_str=tomorrow, branch_id="br_rcp_a1")
            assert len(slots) > 0

            conv = AIReceptionistConversationModel(
                salon_id=salon.id, branch_id="br_rcp_a1", channel="whatsapp",
                channel_account_id="pnid_a", external_user_id="919988776655",
                customer_id="cst_rcp_a", identity_verified=True,
            )
            db.add(conv)
            db.flush()
            from app.services.ai_receptionist.service import get_or_create_settings
            settings = get_or_create_settings(db, salon.id)
            booked = create_confirmed_appointment(
                db, salon=salon, conv=conv, settings=settings,
                service_id=svc.id, date_str=tomorrow, start_time=slots[0]["startTime"],
                customer_name="Aarav Sharma", customer_phone="+919988776655",
                branch_id="br_rcp_a1", idempotency_key="pg_idem_book_1",
            )
            db.commit()
            assert booked["status"] == "confirmed" and booked["price"] == 799.0
        finally:
            db.close()
    finally:
        engine.dispose()
        with root_engine.connect() as conn:
            conn.execute(sa.text(f"DROP DATABASE IF EXISTS {db_name}"))
        root_engine.dispose()


class TestPhoneNormalizationAndAmbiguity:
    def test_e164_normalization_formats_validation_and_ambiguous_matching(self):
        from app.services.ai_receptionist.customer_identity import (
            match_salon_customer_by_phone,
            normalize_phone_e164,
        )

        engine, Session = _make_sqlite_session()
        db = Session()
        _seed_receptionist_salons(db)
        salon_a = db.query(SalonModel).filter(SalonModel.id == "sln_rcp_a").first()
        salon_usd = SalonModel(id="sln_usd", name="NYC Salon", slug="nyc-salon", currency="USD", phone="+12125550100")
        db.add(salon_usd)
        db.flush()

        # Multiple valid formats -> same canonical E.164
        for fmt in ("+91 99887-76655", "09988776655", "00919988776655", "919988776655", "9988776655"):
            assert normalize_phone_e164(fmt, salon=salon_a) == "+919988776655"

        # International formats
        assert normalize_phone_e164("+1 (415) 555-2671", salon=salon_usd) == "+14155552671"
        assert normalize_phone_e164("+44 7911 123456", salon=salon_usd) == "+447911123456"

        # Reject invalid, incomplete, unsupported CC, and bare 10-digit in non-Indian salon
        for bad in ("abc123", "12345", "+9199887", "+99912345678"):
            assert normalize_phone_e164(bad, salon=salon_a) is None
        assert normalize_phone_e164("9988776655", salon=salon_usd) is None

        # Unique match in Salon A, none in Salon B
        cust, ambig = match_salon_customer_by_phone(db, salon_a, "09988776655")
        assert cust is not None and cust.id == "cst_rcp_a" and ambig is False
        salon_b = db.query(SalonModel).filter(SalonModel.id == "sln_rcp_b").first()
        cust_b, ambig_b = match_salon_customer_by_phone(db, salon_b, "+919988776655")
        assert cust_b is None and ambig_b is False

        # Duplicate phone in Salon A -> ambiguous=True, must NOT pick arbitrary customer
        db.add(CustomerModel(
            id="cst_rcp_dup", salon_id="sln_rcp_a", branch_id="br_rcp_a1",
            name="Duplicate User", phone="9988776655", created_at=datetime.utcnow().isoformat(),
        ))
        db.commit()
        cust2, ambig2 = match_salon_customer_by_phone(db, salon_a, "+919988776655")
        assert cust2 is None and ambig2 is True

        db.close()
        engine.dispose()


class TestTrustedIdentityAndOTP:
    def test_adversarial_identity_spoofing_otp_replay_and_cross_conversation(self):
        from app.services.ai_receptionist.customer_identity import (
            is_conversation_identity_trusted,
            verify_webchat_identity_otp,
        )

        engine, Session = _make_sqlite_session()
        db = Session()
        _seed_receptionist_salons(db)
        salon_a = db.query(SalonModel).filter(SalonModel.id == "sln_rcp_a").first()
        salon_b = db.query(SalonModel).filter(SalonModel.id == "sln_rcp_b").first()

        # Client-submitted identity_verified=true rejected by strict schema
        def override_db():
            s = Session()
            try:
                yield s
            finally:
                s.close()

        app.dependency_overrides[get_db] = override_db
        try:
            with TestClient(app) as client:
                sess = client.post("/api/v1/ai-receptionist/webchat/session", json={"salonSlug": "luxe-salon-a"}).json()
                spoof = client.post("/api/v1/ai-receptionist/webchat/message", json={
                    "salonSlug": "luxe-salon-a",
                    "conversationId": sess["conversationId"],
                    "sessionToken": sess["sessionToken"],
                    "message": "Show my appointments",
                    "identity_verified": True,
                })
                assert spoof.status_code == 422
        finally:
            app.dependency_overrides.clear()

        # Forged boolean without verified_method/expiry or expired verification is rejected
        conv1 = AIReceptionistConversationModel(
            id="rcp_conv_1", salon_id="sln_rcp_a", channel="webchat",
            channel_account_id="luxe-salon-a", external_user_id="h1",
            customer_id="cst_rcp_a", identity_verified=True,
        )
        conv2 = AIReceptionistConversationModel(
            id="rcp_conv_2", salon_id="sln_rcp_a", channel="webchat",
            channel_account_id="luxe-salon-a", external_user_id="h2",
            customer_id="cst_rcp_a", identity_verified=False,
        )
        db.add_all([conv1, conv2])
        db.flush()
        assert is_conversation_identity_trusted(conv1, "sln_rcp_a") is False

        conv1.verified_method = "webchat_otp"
        conv1.verified_at = datetime.utcnow() - timedelta(hours=25)
        conv1.verification_expires_at = datetime.utcnow() - timedelta(hours=1)
        assert is_conversation_identity_trusted(conv1, "sln_rcp_a") is False

        # OTP bound to conv1 cannot verify conv2 or salon_b, and cannot be replayed
        db.add(OTPModel(
            email="rcp:sln_rcp_a:rcp_conv_1:aarav@example.com",
            otp_hash=hash_password("112233"),
            expires_at=datetime.utcnow() + timedelta(minutes=5),
        ))
        db.commit()

        with pytest.raises(Exception):
            verify_webchat_identity_otp(db, salon=salon_a, conv=conv2, email="aarav@example.com", otp="112233")
        with pytest.raises(Exception):
            verify_webchat_identity_otp(db, salon=salon_b, conv=conv1, email="aarav@example.com", otp="112233")

        verify_webchat_identity_otp(db, salon=salon_a, conv=conv1, email="aarav@example.com", otp="112233")
        assert is_conversation_identity_trusted(conv1, "sln_rcp_a") is True

        # Replay fails
        with pytest.raises(Exception):
            verify_webchat_identity_otp(db, salon=salon_a, conv=conv1, email="aarav@example.com", otp="112233")

        db.close()
        engine.dispose()


class TestStaffSchedulingAndAvailability:
    def test_staff_status_specialty_branch_buffer_capacity_and_closed_days(self):
        engine, Session = _make_sqlite_session()
        db = Session()
        _seed_receptionist_salons(db)
        salon_a = db.query(SalonModel).filter(SalonModel.id == "sln_rcp_a").first()
        svc_a = db.query(ServiceModel).filter(ServiceModel.id == "svc_rcp_cut_a").first()
        tomorrow = (datetime.utcnow() + timedelta(days=1)).strftime("%Y-%m-%d")

        # 1. Eligible staff in branch a1 returns slots
        slots_ok = compute_available_slots(db, salon=salon_a, service=svc_a, date_str=tomorrow, branch_id="br_rcp_a1")
        assert len(slots_ok) > 0 and all(s["staffId"] == "stf_rcp_maya" for s in slots_ok)

        # 2. Staff on day_off / on_leave / break -> 0 slots
        maya = db.query(StaffModel).filter(StaffModel.id == "stf_rcp_maya").first()
        for off_status in ("day_off", "on_leave", "break"):
            maya.status = off_status
            db.flush()
            assert compute_available_slots(db, salon=salon_a, service=svc_a, date_str=tomorrow, branch_id="br_rcp_a1") == []
        maya.status = "clocked_in"

        # 3. Service-ineligible staff -> 0 slots
        maya.specialties_json = '["Skin Facial"]'
        db.flush()
        assert compute_available_slots(db, salon=salon_a, service=svc_a, date_str=tomorrow, branch_id="br_rcp_a1") == []
        maya.specialties_json = '["Hair"]'

        # 4. Staff assigned to another branch -> 0 slots in br_rcp_a1
        maya.branch_id = "br_rcp_a2"
        db.flush()
        assert compute_available_slots(db, salon=salon_a, service=svc_a, date_str=tomorrow, branch_id="br_rcp_a1") == []
        maya.branch_id = "br_rcp_a1"

        # 5. Buffer check (17:00-17:45 + 5m buffer = 17:50 -> 17:30 overlaps!)
        db.add(AppointmentModel(
            id="apt_buf_1", salon_id="sln_rcp_a", branch_id="br_rcp_a1",
            customer_id="cst_rcp_a", customer_name="Aarav Sharma",
            staff_id="stf_rcp_maya", service_id=svc_a.id, service_name="Haircut",
            date=tomorrow, start_time="17:00", end_time="17:45", duration_minutes=45,
            status="confirmed", created_at=datetime.utcnow().isoformat(),
        ))
        db.flush()
        slots_after = compute_available_slots(db, salon=salon_a, service=svc_a, date_str=tomorrow, branch_id="br_rcp_a1")
        times_after = {s["startTime"] for s in slots_after}
        assert "17:00" not in times_after and "17:30" not in times_after

        # 6. Salon closed -> 0 slots
        salon_a.timing = "Closed"
        db.flush()
        assert compute_available_slots(db, salon=salon_a, service=svc_a, date_str=tomorrow, branch_id="br_rcp_a1") == []

        db.close()
        engine.dispose()


class TestWhatsAppMessagingPolicy:
    def test_24h_service_window_template_requirement_and_opt_out_policy(self):
        import asyncio
        from app.services.whatsapp.salon_service import salon_whatsapp_service

        engine, Session = _make_sqlite_session()
        db = Session()
        _seed_receptionist_salons(db)
        cust = db.query(CustomerModel).filter(CustomerModel.id == "cst_rcp_a").first()

        # 1. Expired 24h window without approved template -> blocked
        cust.whatsapp_last_inbound_at = datetime.utcnow() - timedelta(hours=30)
        db.commit()
        res_exp = asyncio.run(salon_whatsapp_service.dispatch(
            db=db, tenant_id="sln_rcp_a", to_phone="+919988776655", message_text="Hello again",
        ))
        assert res_exp["success"] is False and "24-hour" in res_exp["error"]

        # 2. Expired 24h window WITH APPROVED template -> succeeds
        db.add(WhatsAppTemplateModel(
            tenant_id="sln_rcp_a", template_name="ruvexi_appointment_confirmation",
            language="en_US", category="UTILITY", approval_status="APPROVED", channel_type="SALON",
        ))
        db.commit()
        res_tpl = asyncio.run(salon_whatsapp_service.dispatch(
            db=db, tenant_id="sln_rcp_a", to_phone="+919988776655",
            message_text="Confirmed", template_name="ruvexi_appointment_confirmation",
            template_params=["Aarav", "Haircut", "5 PM"],
        ))
        assert res_tpl["success"] is True

        # 3. Within 24h window -> free-form text succeeds
        cust.whatsapp_last_inbound_at = datetime.utcnow() - timedelta(hours=1)
        db.commit()
        res_ok = asyncio.run(salon_whatsapp_service.dispatch(
            db=db, tenant_id="sln_rcp_a", to_phone="+919988776655", message_text="See you at 5 PM!",
        ))
        assert res_ok["success"] is True

        # 4. Opt-out -> blocked
        cust.whatsapp_opt_in = False
        db.commit()
        res_opt = asyncio.run(salon_whatsapp_service.dispatch(
            db=db, tenant_id="sln_rcp_a", to_phone="+919988776655", message_text="Reminder",
        ))
        assert res_opt["success"] is False

        db.close()
        engine.dispose()

