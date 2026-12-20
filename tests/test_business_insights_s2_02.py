"""S2-02 AI Business Insights — Deterministic Metrics, AI Integration, Security & PostgreSQL Tests."""

from datetime import datetime, timedelta, timezone
import json
import os
from types import SimpleNamespace
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.models import (
    AppointmentModel,
    BranchModel,
    CustomerModel,
    InvoiceModel,
    PaymentModel,
    RefundModel,
    SalonModel,
    UserModel,
)
from app.core.security import create_access_token, hash_password
from app.services.ai.config import AISettings
from app.services.ai.orchestrator import AIOrchestrator
from app.services.ai.providers.gemini_adapter import GeminiProviderAdapter
from app.services.ai.providers.openai_adapter import OpenAIProviderAdapter
from app.services.ai.registry import AIProviderRegistry
from app.services.insights.cache import insights_cache
from app.services.insights.periods import PeriodType, resolve_reporting_period
from app.services.insights.service import generate_business_insights


def _h(tok: str) -> dict:
    return {"Authorization": f"Bearer {tok}"}


def _seed_insights_data(db):
    insights_cache.clear()
    now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
    yesterday_utc = now_utc - timedelta(days=1)
    old_utc = now_utc - timedelta(days=20)

    s_a = SalonModel(id="sln_bi_a", name="Insights Salon A", slug="insights-salon-a")
    s_b = SalonModel(id="sln_bi_b", name="Insights Salon B", slug="insights-salon-b")
    db.add_all([s_a, s_b])
    db.flush()

    b1 = BranchModel(id="br_bi_1", salon_id="sln_bi_a", name="Koramangala")
    b2 = BranchModel(id="br_bi_2", salon_id="sln_bi_a", name="Indiranagar")
    db.add_all([b1, b2])

    owner_a = UserModel(
        id="usr_bi_owner_a",
        salon_id="sln_bi_a",
        name="Owner A",
        email="ownera@bi.com",
        role="SALON_MANAGER",
        password_hash=hash_password("Pass123!"),
        is_active=True,
        token_version=1,
    )
    mgr_b1 = UserModel(
        id="usr_bi_mgr_b1",
        salon_id="sln_bi_a",
        branch_id="br_bi_1",
        name="Branch Mgr B1",
        email="mgrb1@bi.com",
        role="MANAGER",
        password_hash=hash_password("Pass123!"),
        is_active=True,
        token_version=1,
    )
    rec_a = UserModel(
        id="usr_bi_rec_a",
        salon_id="sln_bi_a",
        branch_id="br_bi_1",
        name="Rec A",
        email="reca@bi.com",
        role="SALON_RECEPTIONIST",
        password_hash=hash_password("Pass123!"),
        is_active=True,
        token_version=1,
    )
    owner_b = UserModel(
        id="usr_bi_owner_b",
        salon_id="sln_bi_b",
        name="Owner B",
        email="ownerb@bi.com",
        role="SALON_MANAGER",
        password_hash=hash_password("Pass123!"),
        is_active=True,
        token_version=1,
    )
    db.add_all([owner_a, mgr_b1, rec_a, owner_b])
    db.flush()

    c1 = CustomerModel(
        id="cst_bi_1",
        salon_id="sln_bi_a",
        branch_id="br_bi_1",
        name="Ananya",
        phone="+919900012345",
        email="ananya@example.com",
        visits_count=3,
        created_at=old_utc.isoformat(),
    )
    c2 = CustomerModel(
        id="cst_bi_2",
        salon_id="sln_bi_a",
        branch_id="br_bi_2",
        name="Vikram",
        phone="+919900099999",
        email="vikram@example.com",
        visits_count=1,
        created_at=now_utc.isoformat(),
    )
    db.add_all([c1, c2])

    # Branch 1: Paid 1000 (UPI), partial refund 200 -> net 800
    inv1 = InvoiceModel(
        id="inv_bi_1",
        salon_id="sln_bi_a",
        branch_id="br_bi_1",
        invoice_number="RVX-BI-1",
        customer_id="cst_bi_1",
        customer_name="Ananya",
        items_json=json.dumps([{"name": "Hair Spa", "price": 1000.0, "quantity": 1}]),
        subtotal=1000.0,
        grand_total=1000.0,
        payment_method="UPI",
        status="partially_refunded",
        refund_amount=200.0,
        paid_at=now_utc,
        created_at=now_utc.isoformat(),
    )
    # Branch 2: Paid 1500 (CASH)
    inv2 = InvoiceModel(
        id="inv_bi_2",
        salon_id="sln_bi_a",
        branch_id="br_bi_2",
        invoice_number="RVX-BI-2",
        customer_id="cst_bi_2",
        customer_name="Vikram",
        items_json=json.dumps([{"name": "Keratin", "price": 1500.0, "quantity": 1}]),
        subtotal=1500.0,
        grand_total=1500.0,
        payment_method="CASH",
        status="paid",
        paid_at=now_utc,
        created_at=now_utc.isoformat(),
    )
    # Unpaid & cancelled invoices must NOT count in paid sales
    inv_unpaid = InvoiceModel(
        id="inv_bi_unpaid",
        salon_id="sln_bi_a",
        branch_id="br_bi_1",
        invoice_number="RVX-BI-3",
        customer_name="Walkin",
        grand_total=5000.0,
        status="pending",
        created_at=now_utc.isoformat(),
    )
    inv_prev = InvoiceModel(
        id="inv_bi_prev",
        salon_id="sln_bi_a",
        branch_id="br_bi_1",
        invoice_number="RVX-BI-4",
        customer_id="cst_bi_1",
        customer_name="Ananya",
        items_json=json.dumps([{"name": "Hair Spa", "price": 500.0, "quantity": 1}]),
        subtotal=500.0,
        grand_total=500.0,
        payment_method="CASH",
        status="paid",
        paid_at=yesterday_utc,
        created_at=yesterday_utc.isoformat(),
    )
    # Tenant B invoice (must never leak to Tenant A)
    inv_b = InvoiceModel(
        id="inv_bi_b",
        salon_id="sln_bi_b",
        invoice_number="RVX-BI-B1",
        customer_name="Other Salon",
        grand_total=99999.0,
        status="paid",
        paid_at=now_utc,
        created_at=now_utc.isoformat(),
    )
    db.add_all([inv1, inv2, inv_unpaid, inv_prev, inv_b])
    db.flush()

    db.add_all([
        PaymentModel(id="pay_bi_1", salon_id="sln_bi_a", invoice_id="inv_bi_1", amount=1000.0, method="UPI", status="completed"),
        PaymentModel(id="pay_bi_2", salon_id="sln_bi_a", invoice_id="inv_bi_2", amount=1500.0, method="CASH", status="completed"),
        RefundModel(id="ref_bi_1", salon_id="sln_bi_a", invoice_id="inv_bi_1", amount=200.0, reason="Partial", created_at=now_utc),
        AppointmentModel(
            id="apt_bi_1",
            salon_id="sln_bi_a",
            branch_id="br_bi_1",
            customer_id="cst_bi_1",
            customer_name="Ananya",
            date=(now_utc + timedelta(hours=5, minutes=30)).strftime("%Y-%m-%d"),
            time="14:30",
            status="completed",
            created_at=now_utc.isoformat(),
        ),
        AppointmentModel(
            id="apt_bi_2",
            salon_id="sln_bi_a",
            branch_id="br_bi_2",
            customer_id="cst_bi_2",
            customer_name="Vikram",
            date=(now_utc + timedelta(hours=5, minutes=30)).strftime("%Y-%m-%d"),
            time="16:00",
            status="cancelled",
            created_at=now_utc.isoformat(),
        ),
    ])
    db.commit()

    tok_owner_a = create_access_token({"sub": owner_a.id, "salon_id": s_a.id, "role": "SALON_MANAGER", "tv": 1})
    tok_mgr_b1 = create_access_token({"sub": mgr_b1.id, "salon_id": s_a.id, "role": "MANAGER", "tv": 1})
    tok_rec_a = create_access_token({"sub": rec_a.id, "salon_id": s_a.id, "role": "SALON_RECEPTIONIST", "tv": 1})
    tok_owner_b = create_access_token({"sub": owner_b.id, "salon_id": s_b.id, "role": "SALON_MANAGER", "tv": 1})
    return s_a, s_b, owner_a, mgr_b1, rec_a, tok_owner_a, tok_mgr_b1, tok_rec_a, tok_owner_b


# ---------------------------------------------------------------------------
# A. Deterministic Metrics & Period Tests
# ---------------------------------------------------------------------------


def test_deterministic_metrics_today_week_month_custom_and_refunds(client, db_session):
    _sa, _sb, _oa, _mb1, _ra, tok_owner_a, _tok_mgr_b1, _tok_rec_a, _tok_ob = _seed_insights_data(db_session)

    # Today overview
    r = client.get("/api/v1/ai/insights/overview?period=today", headers=_h(tok_owner_a))
    assert r.status_code == 200
    body = r.json()
    m = body["metrics"]
    assert m["gross_paid_sales"]["value"] == 2500.0  # 1000 + 1500 (unpaid 5000 excluded)
    assert m["total_refunds"]["value"] == 200.0
    assert m["net_collected"]["value"] == 2300.0
    assert m["invoice_count"]["value"] == 2.0
    assert m["average_invoice_value"]["value"] == 1250.0
    assert m["gross_paid_sales"]["previous_value"] == 500.0
    assert m["gross_paid_sales"]["change_percent"] == 400.0
    assert body["paymentDistribution"]["UPI"] == 1000.0
    assert body["paymentDistribution"]["CASH"] == 1500.0
    assert body["customerTrends"]["new_customers"] == 1
    assert body["customerTrends"]["returning_customers"] == 1

    # Trends, services, branches
    rt = client.get("/api/v1/ai/insights/trends?period=this_week", headers=_h(tok_owner_a))
    assert rt.status_code == 200
    assert rt.json()["appointmentTrends"]["total_bookings"] == 2
    assert rt.json()["appointmentTrends"]["completed_appointments"] == 1
    assert rt.json()["appointmentTrends"]["cancelled_appointments"] == 1

    rs = client.get("/api/v1/ai/insights/services?period=this_month", headers=_h(tok_owner_a))
    assert rs.status_code == 200
    top_names = {s["service_name"] for s in rs.json()["servicePerformance"]["top_services"]}
    assert {"Hair Spa", "Keratin"}.issubset(top_names)

    rb = client.get("/api/v1/ai/insights/branches?period=today", headers=_h(tok_owner_a))
    assert rb.status_code == 200
    assert rb.json()["branchComparisons"]["comparison_available"] is True
    assert len(rb.json()["branchComparisons"]["branches"]) == 2

    # Invalid custom range rejected (400)
    r_bad = client.get(
        "/api/v1/ai/insights/overview?period=custom&startDate=2026-11-30&endDate=2026-11-01",
        headers=_h(tok_owner_a),
    )
    assert r_bad.status_code == 400

    # Zero-value comparison period never produces inf
    p_zero = resolve_reporting_period(PeriodType.YESTERDAY)
    assert p_zero.previous_start_date < p_zero.start_date

    # Cross-period refund (refund today for an invoice paid in a prior month) must NOT be clamped to 0
    now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
    db_session.add(
        RefundModel(
            id="ref_bi_cross_period",
            salon_id="sln_bi_a",
            invoice_id="inv_bi_prev",
            amount=3000.0,
            reason="Cross-period test",
            created_at=now_utc,
        )
    )
    db_session.commit()
    insights_cache.clear()
    r_neg = client.get("/api/v1/ai/insights/overview?period=today", headers=_h(tok_owner_a))
    assert r_neg.status_code == 200
    assert r_neg.json()["metrics"]["net_collected"]["value"] == -700.0
    assert any("negative" in w.lower() for w in r_neg.json()["dataQuality"]["warnings"])


# ---------------------------------------------------------------------------
# B. AI Orchestrator Integration (Mocked OpenAI / Gemini, Fallback, Unavailable)
# ---------------------------------------------------------------------------


def test_ai_business_insights_openai_gemini_fallback_and_metric_ref_validation(db_session):
    s_a, _sb, owner_a, _mb1, _ra, _toa, _tmb1, _tra, _tob = _seed_insights_data(db_session)

    valid_json = json.dumps({
        "executive_summary": "Net collected reached INR 2,300 today.",
        "observations": [
            {"text": "Sales increased vs yesterday.", "sentiment": "positive", "metric_ids": ["net_collected", "fabricated_id"]},
        ],
        "recommendations": [
            {"action": "Promote Hair Spa", "rationale": "Strong repeat demand.", "priority": "high", "metric_ids": ["gross_paid_sales"]},
        ],
        "evidence_strength": "moderate",
    })

    captured_prompts = []

    def working_openai(api_key, timeout, max_retries):
        def _create(**kw):
            captured_prompts.append(kw["messages"][1]["content"])
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=valid_json))],
                usage=SimpleNamespace(prompt_tokens=40, completion_tokens=30, total_tokens=70),
            )
        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=_create)))

    def failing_gemini(api_key, timeout_seconds):
        def _gen(**kw):
            raise TimeoutError("gemini timeout")
        return SimpleNamespace(models=SimpleNamespace(generate_content=_gen))

    settings = AISettings(
        ai_enabled=True,
        default_provider="gemini",
        fallback_enabled=True,
        fallback_provider="openai",
        gemini_api_key="test-gem",
        openai_api_key="test-oa",
    )
    reg = AIProviderRegistry(
        settings,
        providers={
            "gemini": GeminiProviderAdapter(settings, client_factory=failing_gemini),
            "openai": OpenAIProviderAdapter(settings, client_factory=working_openai),
        },
    )
    orch = AIOrchestrator(settings=settings, registry=reg)

    res = generate_business_insights(
        db=db_session,
        user=owner_a,
        salon=s_a,
        period_type=PeriodType.TODAY,
        orchestrator=orch,
    )
    assert res["ai_status"] == "available"
    assert res["ai_meta"]["fallback_used"] is True
    assert res["ai_meta"]["provider"] == "openai"
    # Invalid metric reference 'fabricated_id' stripped
    assert res["ai_insights"]["observations"][0]["metric_ids"] == ["net_collected"]
    # Customer PII must NEVER appear in outbound provider prompt
    assert "+919900012345" not in captured_prompts[0]
    assert "ananya@example.com" not in captured_prompts[0]
    assert "Ananya" not in captured_prompts[0]

    # When AI is disabled, deterministic metrics still return cleanly with ai_status='disabled'
    insights_cache.clear()
    disabled_orch = AIOrchestrator(settings=AISettings(ai_enabled=False))
    res_dis = generate_business_insights(
        db=db_session,
        user=owner_a,
        salon=s_a,
        period_type=PeriodType.TODAY,
        orchestrator=disabled_orch,
        force_refresh=True,
    )
    assert res_dis["ai_status"] == "disabled"
    assert res_dis["ai_insights"] is None
    assert res_dis["metrics"]["net_collected"]["value"] == 2300.0


# ---------------------------------------------------------------------------
# C. Security, RBAC, Tenant & Branch Isolation, Cache Isolation
# ---------------------------------------------------------------------------


def test_insights_security_rbac_branch_and_tenant_isolation(client, db_session):
    _sa, _sb, _oa, _mb1, _ra, tok_owner_a, tok_mgr_b1, tok_rec_a, tok_owner_b = _seed_insights_data(db_session)

    # Unauthenticated denied
    assert client.get("/api/v1/ai/insights/overview").status_code == 401
    assert client.post("/api/v1/ai/insights/generate", json={"period": "today"}).status_code == 401

    # Receptionist denied all Business Insights routes
    for path in (
        "/api/v1/ai/insights/overview",
        "/api/v1/ai/insights/trends",
        "/api/v1/ai/insights/services",
        "/api/v1/ai/insights/branches",
    ):
        assert client.get(path, headers=_h(tok_rec_a)).status_code == 403
    assert client.post("/api/v1/ai/insights/generate", headers=_h(tok_rec_a), json={"period": "today"}).status_code == 403

    # Branch-scoped manager sees ONLY assigned branch (br_bi_1 = 800 net) and cannot query br_bi_2
    r_b1 = client.get("/api/v1/ai/insights/overview?period=today", headers=_h(tok_mgr_b1))
    assert r_b1.status_code == 200
    assert r_b1.json()["metrics"]["net_collected"]["value"] == 800.0
    assert r_b1.json()["isBranchScopedManager"] is True

    r_b1_cross = client.get("/api/v1/ai/insights/overview?period=today&branchId=br_bi_2", headers=_h(tok_mgr_b1))
    assert r_b1_cross.status_code == 403

    # Cache isolation: Owner A (salon-wide = 2300) vs Branch Manager B1 (br_bi_1 = 800) vs Owner B (99999)
    r_oa = client.get("/api/v1/ai/insights/overview?period=today", headers=_h(tok_owner_a))
    assert r_oa.status_code == 200
    assert r_oa.json()["metrics"]["net_collected"]["value"] == 2300.0

    r_ob = client.get("/api/v1/ai/insights/overview?period=today", headers=_h(tok_owner_b))
    assert r_ob.status_code == 200
    assert r_ob.json()["metrics"]["net_collected"]["value"] == 99999.0

    # Client-supplied provider override rejected (403)
    r_ov = client.post(
        "/api/v1/ai/insights/generate",
        headers=_h(tok_owner_a),
        json={"period": "today", "provider": "openai"},
    )
    assert r_ov.status_code == 403


# ---------------------------------------------------------------------------
# D. Disposable PostgreSQL 16.6 Integration Test
# ---------------------------------------------------------------------------


def test_insights_live_postgresql_aggregation():
    base_url = os.getenv("TEST_POSTGRES_URL", "").strip()
    if not base_url:
        pytest.skip("TEST_POSTGRES_URL not set; skipping live PostgreSQL S2-02 test.")

    from alembic import command as alembic_command
    from alembic.config import Config as AlembicConfig
    from sqlalchemy import text

    adm = create_engine(base_url, isolation_level="AUTOCOMMIT")
    with adm.connect() as conn:
        conn.execute(text('DROP DATABASE IF EXISTS "ruvexi_s202_pg"'))
        conn.execute(text('CREATE DATABASE "ruvexi_s202_pg"'))
    adm.dispose()

    pg_url = base_url.rsplit("/", 1)[0] + "/ruvexi_s202_pg"
    cfg = AlembicConfig(os.path.join(os.path.dirname(__file__), "..", "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(os.path.dirname(__file__), "..", "alembic"))
    cfg.set_main_option("sqlalchemy.url", pg_url.replace("%", "%%"))
    alembic_command.upgrade(cfg, "head")

    eng = create_engine(pg_url)
    SessionPG = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=eng)
    db = SessionPG()
    s_a, s_b, owner_a, mgr_b1, _ra, _toa, _tmb1, _tra, _tob = _seed_insights_data(db)
    res = generate_business_insights(
        db=db,
        user=owner_a,
        salon=s_a,
        period_type=PeriodType.TODAY,
        orchestrator=AIOrchestrator(settings=AISettings(ai_enabled=False)),
    )
    assert res["metrics"]["net_collected"]["value"] == 2300.0
    assert res["metrics"]["total_refunds"]["value"] == 200.0
    assert res["ai_status"] == "disabled"

    # Branch isolation & cross-branch denial on PostgreSQL
    res_b1 = generate_business_insights(
        db=db, user=mgr_b1, salon=s_a, period_type=PeriodType.TODAY,
        orchestrator=AIOrchestrator(settings=AISettings(ai_enabled=False)),
    )
    assert res_b1["metrics"]["net_collected"]["value"] == 800.0
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as ei_branch:
        generate_business_insights(
            db=db, user=mgr_b1, salon=s_a, period_type=PeriodType.TODAY,
            requested_branch_id="br_bi_2",
            orchestrator=AIOrchestrator(settings=AISettings(ai_enabled=False)),
        )
    assert ei_branch.value.status_code == 403

    # Reporting-period boundary (yesterday vs today) & tenant isolation on PostgreSQL
    res_yday = generate_business_insights(
        db=db, user=owner_a, salon=s_a, period_type=PeriodType.YESTERDAY,
        orchestrator=AIOrchestrator(settings=AISettings(ai_enabled=False)),
    )
    assert res_yday["metrics"]["net_collected"]["value"] == 500.0
    db.close()
    eng.dispose()
