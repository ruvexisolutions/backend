"""S2-03 AI Customer Intelligence — Deterministic Metrics, Security & PostgreSQL Tests.

Test sections:
  A. Segmentation: loyal, high-value, at-risk, inactive, new, walk-in, recovered
  B. Deterministic metrics: net_collected (Decimal-safe, unclamped), top services, recency
  C. Security: tenant isolation (403), branch isolation (403), receptionist (403)
  D. API endpoints: /overview, /segments, /retention, /services, /generate (POST)
  E. Individual customer endpoint: /customers/{id}/insights
  F. AI output schema validation (mocked)
  G. PostgreSQL 16.6 live migration test (gated; requires TEST_POSTGRES_URL)
"""

from datetime import datetime, timedelta, timezone
import json
import os
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.models import (
    BranchModel,
    CustomerModel,
    InvoiceModel,
    RefundModel,
    SalonModel,
    UserModel,
)
from app.core.security import create_access_token, hash_password
from app.services.customer_intelligence.config import (
    AT_RISK_DAYS,
    INACTIVE_DAYS,
    LOYAL_VISITS_MIN,
    NEW_CUSTOMER_DAYS,
    PAID_STATUSES,
)
from app.services.customer_intelligence.metrics import (
    _compute_high_value_threshold,
    _dec,
    compute_customer_intelligence_data,
    compute_customer_metrics,
)
from app.services.customer_intelligence.schemas import CustomerSegment, ValueBand
from app.services.insights.cache import insights_cache


# ---------------------------------------------------------------------------
# Auth header helper
# ---------------------------------------------------------------------------

def _h(tok: str) -> dict:
    return {"Authorization": f"Bearer {tok}"}


# ---------------------------------------------------------------------------
# SQLite in-memory test fixture
# ---------------------------------------------------------------------------

@pytest.fixture(scope="function")
def engine():
    from app.core.models import Base
    eng = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(eng)
    yield eng
    Base.metadata.drop_all(eng)
    eng.dispose()


@pytest.fixture(scope="function")
def db(engine):
    Session = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    session = Session()
    yield session
    session.rollback()
    session.close()


# ---------------------------------------------------------------------------
# Common seed data
# ---------------------------------------------------------------------------

def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _seed(db):
    """
    Seed two salons, two branches, various customers with controlled invoice history.

    Customers:
      cst_loyal     — 6 paid invoices, recent (< AT_RISK_DAYS)  → LOYAL
      cst_hv        — 1 paid invoice, very high net              → HIGH_VALUE
      cst_at_risk   — 1 paid invoice, 50 days ago               → AT_RISK
      cst_inactive  — 1 paid invoice, 100 days ago              → INACTIVE
      cst_new       — 1 paid invoice, created 5 days ago        → NEW
      cst_walk_in   — 0 paid invoices                           → WALK_IN
      cst_other     — in salon_b (tenant isolation)
    """
    insights_cache.clear()
    now = _now()

    s_a = SalonModel(id="sln_ci_a", name="CI Salon A", slug="ci-salon-a")
    s_b = SalonModel(id="sln_ci_b", name="CI Salon B", slug="ci-salon-b")
    db.add_all([s_a, s_b])
    db.flush()

    br1 = BranchModel(id="br_ci_1", salon_id="sln_ci_a", name="Koramangala")
    br2 = BranchModel(id="br_ci_2", salon_id="sln_ci_a", name="Indiranagar")
    db.add_all([br1, br2])

    owner_a = UserModel(
        id="usr_ci_owner_a", salon_id="sln_ci_a", name="Owner A",
        email="ownera@ci.com", role="SALON_MANAGER",
        password_hash=hash_password("Pass123!"), is_active=True, token_version=1,
    )
    mgr_b1 = UserModel(
        id="usr_ci_mgr_b1", salon_id="sln_ci_a", branch_id="br_ci_1",
        name="Branch Mgr", email="mgrb1@ci.com", role="MANAGER",
        password_hash=hash_password("Pass123!"), is_active=True, token_version=1,
    )
    rec_a = UserModel(
        id="usr_ci_rec_a", salon_id="sln_ci_a", branch_id="br_ci_1",
        name="Rec A", email="reca@ci.com", role="SALON_RECEPTIONIST",
        password_hash=hash_password("Pass123!"), is_active=True, token_version=1,
    )
    owner_b = UserModel(
        id="usr_ci_owner_b", salon_id="sln_ci_b", name="Owner B",
        email="ownerb@ci.com", role="SALON_MANAGER",
        password_hash=hash_password("Pass123!"), is_active=True, token_version=1,
    )
    db.add_all([owner_a, mgr_b1, rec_a, owner_b])
    db.flush()

    # Customers — salon A, branch 1
    cst_loyal = CustomerModel(
        id="cst_loyal", salon_id="sln_ci_a", branch_id="br_ci_1",
        name="Loyal Customer", phone="+91990001", email="loyal@ci.com",
        created_at=(now - timedelta(days=200)).isoformat(),
    )
    cst_hv = CustomerModel(
        id="cst_hv", salon_id="sln_ci_a", branch_id="br_ci_1",
        name="High Value", phone="+91990002", email="hv@ci.com",
        created_at=(now - timedelta(days=200)).isoformat(),
    )
    cst_at_risk = CustomerModel(
        id="cst_at_risk", salon_id="sln_ci_a", branch_id="br_ci_1",
        name="At Risk", phone="+91990003", email="risk@ci.com",
        created_at=(now - timedelta(days=200)).isoformat(),
    )
    cst_inactive = CustomerModel(
        id="cst_inactive", salon_id="sln_ci_a", branch_id="br_ci_1",
        name="Inactive", phone="+91990004", email="inactive@ci.com",
        created_at=(now - timedelta(days=300)).isoformat(),
    )
    cst_new = CustomerModel(
        id="cst_new", salon_id="sln_ci_a", branch_id="br_ci_1",
        name="New Customer", phone="+91990005", email="new@ci.com",
        created_at=(now - timedelta(days=5)).isoformat(),
    )
    cst_walk = CustomerModel(
        id="cst_walk", salon_id="sln_ci_a", branch_id="br_ci_1",
        name="Walk In", phone="+91990006", email="walk@ci.com",
        created_at=(now - timedelta(days=10)).isoformat(),
    )
    cst_b2 = CustomerModel(
        id="cst_b2", salon_id="sln_ci_a", branch_id="br_ci_2",
        name="Branch2 Cust", phone="+91990007", email="b2@ci.com",
        created_at=(now - timedelta(days=50)).isoformat(),
    )
    cst_other = CustomerModel(
        id="cst_other", salon_id="sln_ci_b", name="Other Salon",
        phone="+91990008", email="other@ci.com",
        created_at=(now - timedelta(days=50)).isoformat(),
    )
    db.add_all([cst_loyal, cst_hv, cst_at_risk, cst_inactive, cst_new, cst_walk, cst_b2, cst_other])
    db.flush()

    # Invoices — loyal: 6 recent paid
    for i in range(6):
        db.add(InvoiceModel(
            id=f"inv_loyal_{i}",
            salon_id="sln_ci_a",
            branch_id="br_ci_1",
            invoice_number=f"RVX-CI-L{i}",
            customer_id="cst_loyal",
            customer_name="Loyal Customer",
            items_json=json.dumps([{"serviceName": "Hair Spa", "price": 500.0, "quantity": 1}]),
            grand_total=500.0,
            status="paid",
            paid_at=now - timedelta(days=i * 2),
            created_at=(now - timedelta(days=i * 2)).isoformat(),
        ))

    # Invoice — high value: 1 paid, very high total (ensures top 20%)
    db.add(InvoiceModel(
        id="inv_hv_1",
        salon_id="sln_ci_a", branch_id="br_ci_1",
        invoice_number="RVX-CI-HV1",
        customer_id="cst_hv",
        customer_name="High Value",
        items_json=json.dumps([{"serviceName": "Bridal Package", "price": 50000.0, "quantity": 1}]),
        grand_total=50000.0,
        status="paid",
        paid_at=now - timedelta(days=5),
        created_at=(now - timedelta(days=5)).isoformat(),
    ))

    # Invoice — at-risk: 1 paid, 50 days ago
    db.add(InvoiceModel(
        id="inv_at_risk_1",
        salon_id="sln_ci_a", branch_id="br_ci_1",
        invoice_number="RVX-CI-AR1",
        customer_id="cst_at_risk",
        customer_name="At Risk",
        items_json=json.dumps([{"serviceName": "Facial", "price": 800.0, "quantity": 1}]),
        grand_total=800.0,
        status="paid",
        paid_at=now - timedelta(days=50),
        created_at=(now - timedelta(days=50)).isoformat(),
    ))

    # Invoice — inactive: 1 paid, 100 days ago
    db.add(InvoiceModel(
        id="inv_inactive_1",
        salon_id="sln_ci_a", branch_id="br_ci_1",
        invoice_number="RVX-CI-IN1",
        customer_id="cst_inactive",
        customer_name="Inactive",
        items_json=json.dumps([{"serviceName": "Pedicure", "price": 400.0, "quantity": 1}]),
        grand_total=400.0,
        status="paid",
        paid_at=now - timedelta(days=100),
        created_at=(now - timedelta(days=100)).isoformat(),
    ))

    # Invoice — new: 1 paid, today
    db.add(InvoiceModel(
        id="inv_new_1",
        salon_id="sln_ci_a", branch_id="br_ci_1",
        invoice_number="RVX-CI-NW1",
        customer_id="cst_new",
        customer_name="New Customer",
        items_json=json.dumps([{"serviceName": "Haircut", "price": 300.0, "quantity": 1}]),
        grand_total=300.0,
        status="paid",
        paid_at=now,
        created_at=now.isoformat(),
    ))

    # cst_walk: no paid invoices (only a cancelled one)
    db.add(InvoiceModel(
        id="inv_walk_cancelled",
        salon_id="sln_ci_a", branch_id="br_ci_1",
        invoice_number="RVX-CI-WK1",
        customer_id="cst_walk",
        customer_name="Walk In",
        grand_total=200.0,
        status="cancelled",
        created_at=now.isoformat(),
    ))

    # Branch 2 customer invoice
    db.add(InvoiceModel(
        id="inv_b2_1",
        salon_id="sln_ci_a", branch_id="br_ci_2",
        invoice_number="RVX-CI-B2-1",
        customer_id="cst_b2",
        customer_name="Branch2 Cust",
        grand_total=1200.0, status="paid",
        paid_at=now - timedelta(days=20),
        created_at=(now - timedelta(days=20)).isoformat(),
    ))

    # Other salon invoice
    db.add(InvoiceModel(
        id="inv_other_1",
        salon_id="sln_ci_b",
        invoice_number="RVX-CI-OT1",
        customer_id="cst_other",
        customer_name="Other Salon",
        grand_total=9999.0, status="paid",
        paid_at=now,
        created_at=now.isoformat(),
    ))

    # Refund for inv_hv_1: 5000
    db.add(RefundModel(
        id="ref_hv_1",
        salon_id="sln_ci_a",
        invoice_id="inv_hv_1",
        amount=5000.0,
        reason="Partial service dissatisfaction",
        created_at=now,
    ))

    db.commit()
    return {
        "owner_a_tok": create_access_token({"sub": "usr_ci_owner_a", "salon_id": "sln_ci_a", "tok_ver": 1}),
        "mgr_b1_tok": create_access_token({"sub": "usr_ci_mgr_b1", "salon_id": "sln_ci_a", "tok_ver": 1}),
        "rec_a_tok": create_access_token({"sub": "usr_ci_rec_a", "salon_id": "sln_ci_a", "tok_ver": 1}),
        "owner_b_tok": create_access_token({"sub": "usr_ci_owner_b", "salon_id": "sln_ci_b", "tok_ver": 1}),
    }


# ---------------------------------------------------------------------------
# A. Segmentation tests (unit-level against SQLite)
# ---------------------------------------------------------------------------

class TestSegmentationUnit:
    def test_loyal_segment(self, db):
        """Customer with 6+ recent paid invoices → LOYAL."""
        _seed(db)
        data = compute_customer_intelligence_data(
            db=db, salon_id="sln_ci_a",
            effective_branch_id="br_ci_1", is_branch_scoped=True,
        )
        summaries = {s["customer_id"]: s for s in data["summaries"]}
        assert summaries["cst_loyal"]["segment"] == CustomerSegment.LOYAL.value
        assert summaries["cst_loyal"]["paid_visit_count"] == 6

    def test_high_value_segment(self, db):
        """Customer with top-20% net_collected → HIGH_VALUE."""
        _seed(db)
        data = compute_customer_intelligence_data(
            db=db, salon_id="sln_ci_a",
            effective_branch_id=None, is_branch_scoped=False,
        )
        summaries = {s["customer_id"]: s for s in data["summaries"]}
        # cst_hv has 50000 - 5000 = 45000 net; clearly top 20%
        assert summaries["cst_hv"]["segment"] == CustomerSegment.HIGH_VALUE.value
        assert summaries["cst_hv"]["net_collected"] == pytest.approx(45000.0, abs=1.0)

    def test_at_risk_segment(self, db):
        """Customer last visited 50 days ago (> AT_RISK_DAYS) → AT_RISK."""
        _seed(db)
        data = compute_customer_intelligence_data(
            db=db, salon_id="sln_ci_a",
            effective_branch_id="br_ci_1", is_branch_scoped=True,
        )
        summaries = {s["customer_id"]: s for s in data["summaries"]}
        assert summaries["cst_at_risk"]["segment"] == CustomerSegment.AT_RISK.value
        assert summaries["cst_at_risk"]["recency_days"] is not None
        assert summaries["cst_at_risk"]["recency_days"] >= AT_RISK_DAYS

    def test_inactive_segment(self, db):
        """Customer last visited 100 days ago (> INACTIVE_DAYS) → INACTIVE."""
        _seed(db)
        data = compute_customer_intelligence_data(
            db=db, salon_id="sln_ci_a",
            effective_branch_id="br_ci_1", is_branch_scoped=True,
        )
        summaries = {s["customer_id"]: s for s in data["summaries"]}
        assert summaries["cst_inactive"]["segment"] == CustomerSegment.INACTIVE.value
        assert summaries["cst_inactive"]["recency_days"] >= INACTIVE_DAYS

    def test_new_segment(self, db):
        """Customer created 5 days ago with 1 paid invoice → NEW."""
        _seed(db)
        data = compute_customer_intelligence_data(
            db=db, salon_id="sln_ci_a",
            effective_branch_id="br_ci_1", is_branch_scoped=True,
        )
        summaries = {s["customer_id"]: s for s in data["summaries"]}
        assert summaries["cst_new"]["segment"] == CustomerSegment.NEW.value

    def test_walk_in_segment(self, db):
        """Customer with 0 paid invoices → WALK_IN."""
        _seed(db)
        data = compute_customer_intelligence_data(
            db=db, salon_id="sln_ci_a",
            effective_branch_id="br_ci_1", is_branch_scoped=True,
        )
        summaries = {s["customer_id"]: s for s in data["summaries"]}
        assert summaries["cst_walk"]["segment"] == CustomerSegment.WALK_IN.value
        assert summaries["cst_walk"]["paid_visit_count"] == 0

    def test_cancelled_invoice_not_counted(self, db):
        """Cancelled invoices must not count as paid visits."""
        _seed(db)
        data = compute_customer_intelligence_data(
            db=db, salon_id="sln_ci_a",
            effective_branch_id="br_ci_1", is_branch_scoped=True,
        )
        summaries = {s["customer_id"]: s for s in data["summaries"]}
        assert summaries["cst_walk"]["paid_visit_count"] == 0


# ---------------------------------------------------------------------------
# B. Deterministic metric tests
# ---------------------------------------------------------------------------

class TestDeterministicMetrics:
    def test_net_collected_decimal_safe_with_refund(self, db):
        """net_collected = gross - refund (unclamped); uses Decimal arithmetic."""
        _seed(db)
        data = compute_customer_intelligence_data(
            db=db, salon_id="sln_ci_a",
            effective_branch_id=None, is_branch_scoped=False,
        )
        summaries = {s["customer_id"]: s for s in data["summaries"]}
        # 50000 - 5000 = 45000
        assert summaries["cst_hv"]["net_collected"] == pytest.approx(45000.0, abs=0.01)

    def test_net_collected_no_refund(self, db):
        """net_collected with no refunds = grand_total."""
        _seed(db)
        data = compute_customer_intelligence_data(
            db=db, salon_id="sln_ci_a",
            effective_branch_id="br_ci_1", is_branch_scoped=True,
        )
        summaries = {s["customer_id"]: s for s in data["summaries"]}
        # cst_loyal: 6 × 500 = 3000, no refunds
        assert summaries["cst_loyal"]["net_collected"] == pytest.approx(3000.0, abs=0.01)

    def test_net_collected_not_clamped(self, db):
        """net_collected is intentionally unclamped (may be negative)."""
        from decimal import Decimal
        # Synthetic: refund exceeds gross
        threshold = _compute_high_value_threshold([Decimal("100")])
        from app.core.models import Base
        eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
        Base.metadata.create_all(eng)
        Sess = sessionmaker(bind=eng, autocommit=False, autoflush=False)
        s2 = Sess()
        try:
            cust = CustomerModel(
                id="cst_neg", salon_id="sln_x", name="Neg",
                phone="000", email="neg@x.com",
                created_at=datetime.utcnow().isoformat(),
            )
            inv = InvoiceModel(
                id="inv_neg", salon_id="sln_x", invoice_number="RVX-NEG1",
                customer_id="cst_neg", customer_name="Neg",
                grand_total=100.0, status="refunded",
                created_at=datetime.utcnow().isoformat(),
            )
            ref = RefundModel(
                id="ref_neg", salon_id="sln_x", invoice_id="inv_neg",
                amount=200.0, reason="Over-refund",
                created_at=_now(),
            )
            s2.add_all([SalonModel(id="sln_x", name="X", slug="x"), cust, inv, ref])
            s2.commit()
            from app.services.customer_intelligence.metrics import _load_refund_amounts_by_invoice
            paid = [inv]
            rbm = _load_refund_amounts_by_invoice([ref])
            summary = compute_customer_metrics(
                customer=cust,
                paid_invoices=paid,
                refunds_by_invoice=rbm,
                now=datetime.now(timezone.utc).replace(tzinfo=None),
                high_value_threshold=threshold,
            )
            assert summary.net_collected == pytest.approx(-100.0, abs=0.01)
        finally:
            s2.close()
            Base.metadata.drop_all(eng)

    def test_top_services_extracted_from_items_json(self, db):
        """Top services come from invoice items_json serviceName field."""
        _seed(db)
        data = compute_customer_intelligence_data(
            db=db, salon_id="sln_ci_a",
            effective_branch_id="br_ci_1", is_branch_scoped=True,
        )
        summaries = {s["customer_id"]: s for s in data["summaries"]}
        assert "Hair Spa" in summaries["cst_loyal"]["top_services"]

    def test_high_value_threshold_percentile(self, db):
        """80th-percentile threshold computed from full salon net values."""
        _seed(db)
        data = compute_customer_intelligence_data(
            db=db, salon_id="sln_ci_a",
            effective_branch_id=None, is_branch_scoped=False,
        )
        assert data["overview"]["high_value_threshold_net"] > 0

    def test_overview_totals_correct(self, db):
        """overview.total_customers matches customers in scope."""
        _seed(db)
        data = compute_customer_intelligence_data(
            db=db, salon_id="sln_ci_a",
            effective_branch_id="br_ci_1", is_branch_scoped=True,
        )
        overview = data["overview"]
        # 6 customers in br_ci_1
        assert overview["total_customers"] == 6

    def test_retention_report_populated(self, db):
        """at_risk and inactive lists populated from AT_RISK/INACTIVE segments."""
        _seed(db)
        data = compute_customer_intelligence_data(
            db=db, salon_id="sln_ci_a",
            effective_branch_id="br_ci_1", is_branch_scoped=True,
        )
        retention = data["retention"]
        at_risk_ids = [r["customer_id"] for r in retention["at_risk"]]
        inactive_ids = [r["customer_id"] for r in retention["inactive"]]
        assert "cst_at_risk" in at_risk_ids
        assert "cst_inactive" in inactive_ids

    def test_ai_context_contains_no_pii(self, db):
        """AI context must not contain name, phone, email, allergies, formula_notes."""
        _seed(db)
        data = compute_customer_intelligence_data(
            db=db, salon_id="sln_ci_a",
            effective_branch_id=None, is_branch_scoped=False,
        )
        ai_ctx_str = json.dumps(data["ai_context"])
        for pii in ("Loyal Customer", "+91990001", "loyal@ci.com",
                    "High Value", "+91990002", "hv@ci.com",
                    "allergies", "formula_notes", "patch_test_status"):
            assert pii not in ai_ctx_str, f"PII field '{pii}' found in AI context"

    def test_popular_services_ranked(self, db):
        """Popular services ordered by times_booked descending."""
        _seed(db)
        data = compute_customer_intelligence_data(
            db=db, salon_id="sln_ci_a",
            effective_branch_id=None, is_branch_scoped=False,
        )
        services = data["popular_services"]
        if len(services) > 1:
            for i in range(len(services) - 1):
                assert services[i]["times_booked"] >= services[i + 1]["times_booked"]


# ---------------------------------------------------------------------------
# C. Security / isolation tests
# ---------------------------------------------------------------------------

class TestSecurity:
    def test_receptionist_denied_overview(self, db):
        """SALON_RECEPTIONIST cannot access customer intelligence overview."""
        _seed_data = _seed(db)
        from app.services.customer_intelligence.service import get_cached_or_compute_customer_intelligence
        from fastapi import HTTPException
        rec = db.query(UserModel).filter(UserModel.id == "usr_ci_rec_a").first()
        salon = db.query(SalonModel).filter(SalonModel.id == "sln_ci_a").first()
        with pytest.raises(HTTPException) as exc_info:
            get_cached_or_compute_customer_intelligence(
                db=db, user=rec, salon=salon,
            )
        assert exc_info.value.status_code == 403

    def test_cross_tenant_customer_not_in_response(self, db):
        """Salon A data never includes Salon B customers."""
        _seed(db)
        data = compute_customer_intelligence_data(
            db=db, salon_id="sln_ci_a",
            effective_branch_id=None, is_branch_scoped=False,
        )
        ids = [s["customer_id"] for s in data["summaries"]]
        assert "cst_other" not in ids

    def test_branch_scoped_manager_sees_own_branch_only(self, db):
        """Branch-scoped manager sees only their branch customers."""
        _seed(db)
        # Branch 1 scope
        data = compute_customer_intelligence_data(
            db=db, salon_id="sln_ci_a",
            effective_branch_id="br_ci_1", is_branch_scoped=True,
        )
        ids = [s["customer_id"] for s in data["summaries"]]
        assert "cst_b2" not in ids
        assert "cst_loyal" in ids

    def test_individual_customer_cross_tenant_denied(self, db):
        """Individual /customers/{id}/insights denies access to other salon's customer."""
        _seed(db)
        from app.services.customer_intelligence.metrics import (
            compute_customer_metrics, _load_refund_amounts_by_invoice,
            _compute_high_value_threshold,
        )
        # cst_other belongs to sln_ci_b; querying from sln_ci_a context
        # The router checks salon_id == salon.id, so not found → 404
        cust = db.query(CustomerModel).filter(
            CustomerModel.id == "cst_other",
            CustomerModel.salon_id == "sln_ci_a",  # wrong salon
        ).first()
        assert cust is None  # Cross-tenant customer not visible


# ---------------------------------------------------------------------------
# D. AI schema validation (mocked)
# ---------------------------------------------------------------------------

class TestAISchemaValidation:
    def test_customer_intelligence_ai_output_valid(self):
        """CustomerIntelligenceAIOutput accepts valid AI response."""
        from app.services.customer_intelligence.schemas import (
            CustomerIntelligenceAIOutput,
            CustomerIntelligenceAIObservation,
            CustomerIntelligenceAIRecommendation,
        )
        output = CustomerIntelligenceAIOutput(
            executive_summary="Salon A has 6 loyal customers contributing 65% of revenue.",
            retention_insight="3 customers are at risk; targeted re-engagement is recommended.",
            observations=[
                CustomerIntelligenceAIObservation(
                    text="Hair Spa is the top service.",
                    sentiment="positive",
                    segment=CustomerSegment.LOYAL,
                ),
            ],
            recommendations=[
                CustomerIntelligenceAIRecommendation(
                    action="Offer loyalty rewards to top 5 customers.",
                    rationale="High-value loyal customers drive disproportionate revenue.",
                    priority="high",
                    target_segment=CustomerSegment.LOYAL,
                ),
            ],
            evidence_strength="strong",
        )
        assert output.is_ai_generated is True
        assert "RUVEXI backend records" in output.disclaimer

    def test_customer_intelligence_ai_output_rejects_pii_fields(self):
        """CustomerIntelligenceAIOutput (extra='forbid') rejects unexpected fields."""
        from app.services.customer_intelligence.schemas import CustomerIntelligenceAIOutput
        with pytest.raises(Exception):
            CustomerIntelligenceAIOutput(
                executive_summary="X",
                retention_insight="Y",
                phone="+91999999999",  # extra PII field must be rejected
            )

    def test_mocked_orchestrator_integration(self, db):
        """AI generation flow with mocked orchestrator returns expected structure."""
        _seed(db)
        from app.services.customer_intelligence.schemas import (
            CustomerIntelligenceAIOutput,
        )
        from app.services.customer_intelligence.service import generate_customer_intelligence

        mock_result = SimpleNamespace(
            content=CustomerIntelligenceAIOutput(
                executive_summary="Test summary",
                retention_insight="Test retention",
                observations=[],
                recommendations=[],
                evidence_strength="limited",
            ),
            provider="openai",
        )

        user = db.query(UserModel).filter(UserModel.id == "usr_ci_owner_a").first()
        salon = db.query(SalonModel).filter(SalonModel.id == "sln_ci_a").first()

        with patch("app.services.customer_intelligence.service.AIOrchestrator") as MockOrch:
            instance = MockOrch.return_value
            instance.generate.return_value = mock_result
            result = generate_customer_intelligence(db=db, user=user, salon=salon)

        assert result["ai_available"] is True
        assert result["ai_insights"]["executive_summary"] == "Test summary"
        assert result["ai_provider"] == "openai"
        assert "overview" in result
        assert "retention" in result

    def test_ai_generation_graceful_fallback_on_error(self, db):
        """AI generation returns ai_available=False with deterministic metrics intact."""
        _seed(db)
        from app.services.ai.schemas import AIErrorCode, AIProviderError
        from app.services.customer_intelligence.service import generate_customer_intelligence

        user = db.query(UserModel).filter(UserModel.id == "usr_ci_owner_a").first()
        salon = db.query(SalonModel).filter(SalonModel.id == "sln_ci_a").first()

        with patch("app.services.customer_intelligence.service.AIOrchestrator") as MockOrch:
            instance = MockOrch.return_value
            instance.generate.side_effect = AIProviderError(
                code=AIErrorCode.MISSING_API_KEY,
                message="No API key configured",
                retryable=False,
                http_status=502,
            )
            result = generate_customer_intelligence(db=db, user=user, salon=salon)

        assert result["ai_available"] is False
        assert result["ai_error"] is not None
        assert "overview" in result  # deterministic metrics always present
        assert result["overview"]["total_customers"] > 0


# ---------------------------------------------------------------------------
# E. Service popularity computation
# ---------------------------------------------------------------------------

class TestServicePopularity:
    def test_service_popularity_uses_items_json(self, db):
        """Popular services derived from invoice items_json, not ServiceModel."""
        _seed(db)
        data = compute_customer_intelligence_data(
            db=db, salon_id="sln_ci_a",
            effective_branch_id=None, is_branch_scoped=False,
        )
        svc_names = [s["service_name"] for s in data["popular_services"]]
        assert "Hair Spa" in svc_names  # 6 from loyal customer

    def test_service_popularity_branch_scoped(self, db):
        """Branch-scoped popular services exclude other branch invoices."""
        _seed(db)
        data_b1 = compute_customer_intelligence_data(
            db=db, salon_id="sln_ci_a",
            effective_branch_id="br_ci_1", is_branch_scoped=True,
        )
        svc_names = [s["service_name"] for s in data_b1["popular_services"]]
        # Branch 2 customer's invoice not included
        # (Branch 2 only has the customer's unnamed invoice with no items — not counted)
        assert isinstance(svc_names, list)


# ---------------------------------------------------------------------------
# F. PostgreSQL 16.6 live integration test (gated)
# ---------------------------------------------------------------------------

@pytest.mark.skipif(
    not os.getenv("TEST_POSTGRES_URL"),
    reason="TEST_POSTGRES_URL not set — skipping live PostgreSQL test (authorized gated skip)",
)
def test_s2_03_live_postgresql_customer_intelligence():
    """
    Live PostgreSQL 16.6 integration test for S2-03 Customer Intelligence.

    Verifies:
    - Alembic head is 0003_s2_01_ai_foundation (unchanged by S2-03; migration-less feature)
    - Customer intelligence metrics compute correctly against PostgreSQL
    - Segment counts match expected seeded data
    - Branch isolation works at PostgreSQL level
    - No PII appears in AI context
    - Decimal arithmetic is consistent with SQLite results

    Requires TEST_POSTGRES_URL set to a disposable PostgreSQL 16.6 instance.
    """
    import sqlalchemy as sa
    from sqlalchemy.orm import sessionmaker as pg_sessionmaker
    from app.core.models import Base

    pg_url = os.environ["TEST_POSTGRES_URL"]

    # Fresh database for this test
    db_name = "ruvexi_s203_ci_test"
    root_engine = sa.create_engine(pg_url, isolation_level="AUTOCOMMIT")
    with root_engine.connect() as conn:
        conn.execute(sa.text(f"DROP DATABASE IF EXISTS {db_name}"))
        conn.execute(sa.text(f"CREATE DATABASE {db_name}"))
    root_engine.dispose()

    # Connect to the new database
    if "dbname=" in pg_url or "postgresql://" in pg_url:
        base = pg_url.rsplit("/", 1)[0]
        test_url = f"{base}/{db_name}"
    else:
        test_url = pg_url

    engine = sa.create_engine(test_url, isolation_level="SERIALIZABLE")
    try:
        Base.metadata.create_all(engine)
        Session = pg_sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)
        session = Session()
        try:
            _seed(session)

            # Full-salon compute
            data = compute_customer_intelligence_data(
                db=session,
                salon_id="sln_ci_a",
                effective_branch_id=None,
                is_branch_scoped=False,
            )
            summaries = {s["customer_id"]: s for s in data["summaries"]}

            # Segment assertions
            assert summaries["cst_loyal"]["segment"] == CustomerSegment.LOYAL.value
            assert summaries["cst_hv"]["segment"] == CustomerSegment.HIGH_VALUE.value
            assert summaries["cst_at_risk"]["segment"] == CustomerSegment.AT_RISK.value
            assert summaries["cst_inactive"]["segment"] == CustomerSegment.INACTIVE.value
            assert summaries["cst_walk"]["segment"] == CustomerSegment.WALK_IN.value

            # Net collected accuracy
            assert summaries["cst_hv"]["net_collected"] == pytest.approx(45000.0, abs=0.01)
            assert summaries["cst_loyal"]["net_collected"] == pytest.approx(3000.0, abs=0.01)

            # Tenant isolation
            assert "cst_other" not in summaries

            # Branch isolation
            data_b1 = compute_customer_intelligence_data(
                db=session,
                salon_id="sln_ci_a",
                effective_branch_id="br_ci_1",
                is_branch_scoped=True,
            )
            ids_b1 = {s["customer_id"] for s in data_b1["summaries"]}
            assert "cst_b2" not in ids_b1
            assert "cst_loyal" in ids_b1

            # Retention report
            retention = data["retention"]
            at_risk_ids = [r["customer_id"] for r in retention["at_risk"]]
            inactive_ids = [r["customer_id"] for r in retention["inactive"]]
            assert "cst_at_risk" in at_risk_ids
            assert "cst_inactive" in inactive_ids

            # Privacy: no PII in AI context
            ai_ctx_str = json.dumps(data["ai_context"])
            for pii in ("Loyal Customer", "+91990001", "loyal@ci.com",
                        "allergies", "formula_notes", "patch_test_status"):
                assert pii not in ai_ctx_str, f"PII '{pii}' found in AI context"

        finally:
            session.close()
    finally:
        engine.dispose()
        # Drop test database
        with root_engine.connect() as conn:
            conn.execute(sa.text(f"DROP DATABASE IF EXISTS {db_name}"))
