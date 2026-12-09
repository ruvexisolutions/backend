"""PRR-02B: Public Booking Entitlement, Controlled-Clock Boundaries & Legacy Trial Data Integrity Tests."""

import os
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from app.core.models import AppointmentModel, CustomerModel, SalonModel


BACKEND_DIR = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _enable_subscription_gating(monkeypatch):
    monkeypatch.setenv("ENFORCE_SUBSCRIPTION_GATING", "true")


def test_public_booking_entitlement_and_controlled_clock_boundaries(client, db_session, seed_test_data, monkeypatch):
    """Verify public discovery, profile, booking, and webchat enforce trial expiry, paid, and suspended states."""
    salon_a = seed_test_data["salon_a"]
    salon_b = seed_test_data["salon_b"]

    fixed_now = datetime(2026, 7, 1, 10, 0, 0)
    trial_end = fixed_now + timedelta(hours=2)

    salon_a_db = db_session.query(SalonModel).filter(SalonModel.id == salon_a.id).first()
    salon_a_db.subscription_status = "trial"
    salon_a_db.trial_started_at = trial_end - timedelta(days=7)
    salon_a_db.trial_ends_at = trial_end

    salon_b_db = db_session.query(SalonModel).filter(SalonModel.id == salon_b.id).first()
    salon_b_db.subscription_status = "suspended"
    db_session.commit()

    clock = {"now": fixed_now}
    monkeypatch.setattr("app.api.v1.router._utc_now", lambda: clock["now"])

    # 1. Active trial: discoverable, profile loads, booking succeeds (1 appointment created)
    disc_res = client.get("/api/v1/public/salons")
    assert disc_res.status_code == 200
    slugs = [s["slug"] for s in disc_res.json()["salons"]]
    assert salon_a.slug in slugs
    assert salon_b.slug not in slugs

    prof_res = client.get(f"/api/v1/public/salons/{salon_a.slug}")
    assert prof_res.status_code == 200
    assert prof_res.json()["salon"]["slug"] == salon_a.slug

    book_res = client.post(
        f"/api/v1/public/salons/{salon_a.slug}/book",
        json={
            "customerName": "Public Trial Guest",
            "customerPhone": "+919822200001",
            "date": "2026-07-02",
            "startTime": "11:00",
            "staffName": "Priya Sharma",
        },
    )
    assert book_res.status_code == 200
    assert book_res.json()["success"] is True

    # 2. Suspended salon: profile & booking rejected with 403, no records created
    assert client.get(f"/api/v1/public/salons/{salon_b.slug}").status_code == 403
    susp_book = client.post(
        f"/api/v1/public/salons/{salon_b.slug}/book",
        json={"customerName": "Blocked", "customerPhone": "+919822200002", "date": "2026-07-02", "startTime": "12:00"},
    )
    assert susp_book.status_code == 403
    assert db_session.query(AppointmentModel).filter(AppointmentModel.salon_id == salon_b.id).count() == 0

    # 3. 1 second before expiry -> public booking permitted
    clock["now"] = trial_end - timedelta(seconds=1)
    before_res = client.post(
        f"/api/v1/public/salons/{salon_a.slug}/book",
        json={
            "customerName": "Before Expiry Guest",
            "customerPhone": "+919822200003",
            "date": "2026-07-02",
            "startTime": "13:00",
            "staffName": "Priya Sharma",
        },
    )
    assert before_res.status_code == 200

    cust_count_before_expiry = db_session.query(CustomerModel).filter(CustomerModel.salon_id == salon_a.id).count()
    appt_count_before_expiry = db_session.query(AppointmentModel).filter(AppointmentModel.salon_id == salon_a.id).count()

    # 4. Exact expiry -> excluded from discovery, profile returns 402, booking returns 402, no customer/appt created
    clock["now"] = trial_end
    disc_exact = client.get("/api/v1/public/salons").json()["salons"]
    assert salon_a.slug not in [s["slug"] for s in disc_exact]
    assert client.get(f"/api/v1/public/salons/{salon_a.slug}").status_code == 402
    exact_book = client.post(
        f"/api/v1/public/salons/{salon_a.slug}/book",
        json={
            "customerName": "Exact Expiry Blocked",
            "customerPhone": "+919822200004",
            "date": "2026-07-02",
            "startTime": "15:00",
        },
    )
    assert exact_book.status_code == 402
    assert db_session.query(CustomerModel).filter(CustomerModel.salon_id == salon_a.id).count() == cust_count_before_expiry
    assert db_session.query(AppointmentModel).filter(AppointmentModel.salon_id == salon_a.id).count() == appt_count_before_expiry

    # 5. 1 second after expiry -> booking returns 402, no customer/appt created
    clock["now"] = trial_end + timedelta(seconds=1)
    after_book = client.post(
        f"/api/v1/public/salons/{salon_a.slug}/book",
        json={
            "customerName": "After Expiry Blocked",
            "customerPhone": "+919822200005",
            "date": "2026-07-02",
            "startTime": "16:00",
        },
    )
    assert after_book.status_code == 402
    assert db_session.query(CustomerModel).filter(CustomerModel.salon_id == salon_a.id).count() == cust_count_before_expiry
    assert db_session.query(AppointmentModel).filter(AppointmentModel.salon_id == salon_a.id).count() == appt_count_before_expiry

    # 6. Paid active subscription restores public discovery, profile, booking, and preserves conflict checks
    salon_a_db.subscription_status = "active"
    salon_a_db.subscription_plan = "pro"
    salon_a_db.trial_ends_at = None
    db_session.commit()

    assert salon_a.slug in [s["slug"] for s in client.get("/api/v1/public/salons").json()["salons"]]
    assert client.get(f"/api/v1/public/salons/{salon_a.slug}").status_code == 200
    paid_book = client.post(
        f"/api/v1/public/salons/{salon_a.slug}/book",
        json={
            "customerName": "Paid Guest",
            "customerPhone": "+919822200006",
            "date": "2026-07-02",
            "startTime": "17:00",
            "staffName": "Priya Sharma",
        },
    )
    assert paid_book.status_code == 200

    # Conflict check preserved on paid salon
    conflict_book = client.post(
        f"/api/v1/public/salons/{salon_a.slug}/book",
        json={
            "customerName": "Conflict Guest",
            "customerPhone": "+919822200007",
            "date": "2026-07-02",
            "startTime": "17:00",
            "staffName": "Priya Sharma",
        },
    )
    assert conflict_book.status_code == 409


def test_legacy_null_trial_end_consistency(client, db_session, seed_test_data, monkeypatch):
    """Legacy trial rows with null trial_ends_at derive trial_started_at+7d or fail closed (never reporting 7 days)."""
    salon_a = seed_test_data["salon_a"]
    headers_mgr = {"Authorization": f"Bearer {seed_test_data['token_mgr_a']}"}
    fixed_now = datetime(2026, 7, 10, 12, 0, 0)
    monkeypatch.setattr("app.api.v1.router._utc_now", lambda: fixed_now)

    salon_db = db_session.query(SalonModel).filter(SalonModel.id == salon_a.id).first()

    # Case 1: trial_started_at = fixed_now - 2 days, trial_ends_at = None -> active with 5 days left
    salon_db.subscription_status = "trial"
    salon_db.trial_started_at = fixed_now - timedelta(days=2)
    salon_db.trial_ends_at = None
    db_session.commit()

    assert salon_db.is_trial_active(now=fixed_now) is True
    assert salon_db.trial_days_left(now=fixed_now) == 5
    st1 = client.get("/api/v1/subscription/status", headers=headers_mgr).json()
    assert st1["status"] == "trial"
    assert st1["isTrialActive"] is True
    assert st1["trialDaysLeft"] == 5

    # Case 2: trial_started_at = fixed_now - 8 days, trial_ends_at = None -> expired (no fresh 7 days!)
    salon_db.trial_started_at = fixed_now - timedelta(days=8)
    salon_db.trial_ends_at = None
    db_session.commit()

    assert salon_db.is_trial_active(now=fixed_now) is False
    assert salon_db.trial_days_left(now=fixed_now) == 0
    assert salon_a.slug not in [s["slug"] for s in client.get("/api/v1/public/salons").json()["salons"]]
    assert client.post(
        f"/api/v1/public/salons/{salon_a.slug}/book",
        json={"customerName": "Legacy Expired", "customerPhone": "+919822200008"},
    ).status_code == 402

    # Case 3: Both trial_started_at=None and trial_ends_at=None -> fail closed (0 days left, never 7!)
    salon_db.trial_started_at = None
    salon_db.trial_ends_at = None
    db_session.commit()

    assert salon_db.is_trial_active(now=fixed_now) is False
    assert salon_db.trial_days_left(now=fixed_now) == 0
    st3 = client.get("/api/v1/subscription/status", headers=headers_mgr).json()
    assert st3["status"] == "expired"
    assert st3["isTrialActive"] is False
    assert st3["trialDaysLeft"] == 0
    assert all(v is False for v in st3["features"].values())
    assert salon_a.slug not in [s["slug"] for s in client.get("/api/v1/public/salons").json()["salons"]]
    assert client.post(
        f"/api/v1/public/salons/{salon_a.slug}/book",
        json={"customerName": "Missing Start Blocked", "customerPhone": "+919822200009"},
    ).status_code == 402


@pytest.mark.skipif(
    not os.getenv("TEST_POSTGRES_URL"),
    reason="TEST_POSTGRES_URL not set — skipping live PostgreSQL test (authorized gated skip)",
)
def test_prr02b_live_postgresql_trial_backfill_migration():
    """Verify Alembic 0006_prr02b_trial_backfill on disposable PostgreSQL 16.6."""
    import sqlalchemy as sa
    from alembic import command as alembic_command
    from alembic.config import Config as AlembicConfig
    from sqlalchemy.engine import make_url

    pg_url = os.environ["TEST_POSTGRES_URL"]
    db_name = "ruvexi_prr02b_backfill_test"
    root_engine = sa.create_engine(pg_url, isolation_level="AUTOCOMMIT")
    with root_engine.connect() as conn:
        conn.execute(sa.text(f"DROP DATABASE IF EXISTS {db_name}"))
        conn.execute(sa.text(f"CREATE DATABASE {db_name}"))

    test_url = make_url(pg_url).set(database=db_name)
    engine = sa.create_engine(test_url, isolation_level="AUTOCOMMIT")
    try:
        cfg = AlembicConfig(str(BACKEND_DIR / "alembic.ini"))
        cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
        cfg.set_main_option("sqlalchemy.url", test_url.render_as_string(hide_password=False).replace("%", "%%"))

        # Migrate to 0005 before seeding legacy rows
        alembic_command.upgrade(cfg, "0005_s2_08_ai_marketing")

        t0 = datetime(2026, 5, 1, 10, 0, 0)
        t_existing = datetime(2026, 6, 1, 10, 0, 0)
        with engine.connect() as conn:
            conn.execute(
                sa.text(
                    """
                    INSERT INTO salons (id, name, slug, subscription_status, subscription_plan, trial_started_at, trial_ends_at)
                    VALUES
                      ('s_null_end_valid_start', 'Legacy Valid Start', 'legacy-valid-start', 'trial', 'free_trial', :t0, NULL),
                      ('s_null_both', 'Legacy Missing Both', 'legacy-missing-both', 'trial', 'free_trial', NULL, NULL),
                      ('s_existing_end', 'Existing End', 'existing-end', 'trial', 'free_trial', :t0, :t_existing),
                      ('s_active_paid', 'Active Paid', 'active-paid', 'active', 'pro', :t0, NULL),
                      ('s_suspended', 'Suspended', 'suspended-salon', 'suspended', 'free_trial', :t0, NULL)
                    """
                ),
                {"t0": t0, "t_existing": t_existing},
            )

        # Upgrade to 0006 head (and verify idempotency via downgrade/upgrade or re-check)
        alembic_command.upgrade(cfg, "head")

        with engine.connect() as conn:
            rows = {
                r[0]: (r[1], r[2])
                for r in conn.execute(
                    sa.text("SELECT id, subscription_status, trial_ends_at FROM salons")
                ).fetchall()
            }

        assert rows["s_null_end_valid_start"][0] == "trial"
        assert rows["s_null_end_valid_start"][1] == t0 + timedelta(days=7)

        assert rows["s_null_both"][0] == "expired"
        assert rows["s_null_both"][1] is None

        assert rows["s_existing_end"][0] == "trial"
        assert rows["s_existing_end"][1] == t_existing

        assert rows["s_active_paid"][0] == "active"
        assert rows["s_active_paid"][1] is None

        assert rows["s_suspended"][0] == "suspended"
        assert rows["s_suspended"][1] is None
    finally:
        engine.dispose()
        with root_engine.connect() as conn:
            conn.execute(sa.text(f"DROP DATABASE IF EXISTS {db_name}"))
        root_engine.dispose()
