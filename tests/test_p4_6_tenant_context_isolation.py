"""P4.6 Local Tenant Context, Connection Reuse, Concurrency & JWT Claim Isolation Tests."""

from concurrent.futures import ThreadPoolExecutor
from fastapi.testclient import TestClient
from jose import jwt
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import QueuePool

from app.core.database import Base, get_db
from app.core.models import CustomerModel, SalonModel, UserModel
from app.core.security import ALGORITHM, SECRET_KEY, create_access_token, hash_password
from app.main import app


def _setup_pooled_db(tmp_path):
    db_file = tmp_path / "p4_6_pool.db"
    eng = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False},
        poolclass=QueuePool,
        pool_size=2,
        max_overflow=0,
    )
    Session = sessionmaker(autocommit=False, autoflush=False, bind=eng)
    Base.metadata.create_all(bind=eng)

    db = Session()
    db.add(SalonModel(id="salon_a", name="Alpha", slug="alpha", city="Mumbai", currency="₹"))
    db.add(SalonModel(id="salon_b", name="Beta", slug="beta", city="Delhi", currency="₹"))
    db.add(
        UserModel(
            id="usr_a",
            salon_id="salon_a",
            name="Owner A",
            email="ownera@example.test",
            role="owner",
            password_hash=hash_password("Pass1234!"),
            is_active=True,
            token_version=1,
        )
    )
    db.add(
        UserModel(
            id="usr_b",
            salon_id="salon_b",
            name="Owner B",
            email="ownerb@example.test",
            role="owner",
            password_hash=hash_password("Pass1234!"),
            is_active=True,
            token_version=1,
        )
    )
    db.add(CustomerModel(id="cust_a", salon_id="salon_a", name="Alpha Only Client", phone="+919900000001"))
    db.add(CustomerModel(id="cust_b", salon_id="salon_b", name="Beta Only Client", phone="+919900000002"))
    db.commit()
    db.close()
    return eng, Session


def test_connection_reuse_after_failed_request_isolates_tenants(tmp_path, monkeypatch):
    monkeypatch.setenv("RUVEXI_ENV", "test")
    eng, Session = _setup_pooled_db(tmp_path)

    def override_get_db():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        client = TestClient(app)
        token_a = create_access_token({"sub": "usr_a", "salon_id": "salon_a", "role": "owner", "tv": 1})
        token_b = create_access_token({"sub": "usr_b", "salon_id": "salon_b", "role": "owner", "tv": 1})

        # 1. Salon A request succeeds
        r1 = client.get("/api/v1/customers", headers={"Authorization": f"Bearer {token_a}"})
        assert r1.status_code == 200
        assert "Alpha Only Client" in str(r1.json())
        assert "Beta Only Client" not in str(r1.json())

        # 2. Failed/unauthorized write from Salon A on Salon B resource
        r_fail = client.put(
            "/api/v1/customers/cust_b",
            json={"name": "CrossTenantAttempt"},
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert r_fail.status_code in (403, 404)

        # 3. Subsequent Salon B request reusing pooled connection sees only Salon B
        r2 = client.get("/api/v1/customers", headers={"Authorization": f"Bearer {token_b}"})
        assert r2.status_code == 200
        assert "Beta Only Client" in str(r2.json())
        assert "Alpha Only Client" not in str(r2.json())
    finally:
        app.dependency_overrides.clear()
        eng.dispose()


def test_concurrent_salon_a_and_b_requests_never_leak(tmp_path, monkeypatch):
    monkeypatch.setenv("RUVEXI_ENV", "test")
    eng, Session = _setup_pooled_db(tmp_path)

    def override_get_db():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        client = TestClient(app)
        token_a = create_access_token({"sub": "usr_a", "salon_id": "salon_a", "role": "owner", "tv": 1})
        token_b = create_access_token({"sub": "usr_b", "salon_id": "salon_b", "role": "owner", "tv": 1})

        def call_tenant(is_a: bool):
            tok = token_a if is_a else token_b
            res = client.get("/api/v1/customers", headers={"Authorization": f"Bearer {tok}"})
            assert res.status_code == 200
            body = str(res.json())
            if is_a:
                assert "Alpha Only Client" in body
                assert "Beta Only Client" not in body
            else:
                assert "Beta Only Client" in body
                assert "Alpha Only Client" not in body
            return True

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(call_tenant, [i % 2 == 0 for i in range(24)]))
        assert all(results)
    finally:
        app.dependency_overrides.clear()
        eng.dispose()


def test_forged_jwt_claims_and_unauthorized_salon_switching_rejected(tmp_path, monkeypatch):
    monkeypatch.setenv("RUVEXI_ENV", "test")
    eng, Session = _setup_pooled_db(tmp_path)

    def override_get_db():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        client = TestClient(app)

        # Forged salon_id claim inside valid usr_a token cannot grant access to salon_b
        forged_claim_tok = create_access_token({"sub": "usr_a", "salon_id": "salon_b", "role": "owner", "tv": 1})
        res_forged = client.get(
            "/api/v1/customers?salon_id=salon_b",
            headers={"Authorization": f"Bearer {forged_claim_tok}", "X-Salon-Id": "salon_b"},
        )
        assert res_forged.status_code == 200
        assert "Beta Only Client" not in str(res_forged.json())
        assert "Alpha Only Client" in str(res_forged.json())

        # Wrong issuer, missing sub, alg=none, invalid signature all rejected with 401
        bad_iss = jwt.encode({"sub": "usr_a", "iss": "evil-issuer", "exp": 9999999999}, SECRET_KEY, algorithm=ALGORITHM)
        no_sub = jwt.encode({"iss": "ruvexi-api", "exp": 9999999999}, SECRET_KEY, algorithm=ALGORITHM)
        bad_sig = jwt.encode({"sub": "usr_a", "iss": "ruvexi-api", "exp": 9999999999}, "wrong-secret", algorithm=ALGORITHM)

        for tok in (bad_iss, no_sub, bad_sig, "eyJhbGciOiJub25lIn0.eyJzdWIiOiJ1c3JfYSJ9."):
            r = client.get("/api/v1/customers", headers={"Authorization": f"Bearer {tok}"})
            assert r.status_code == 401
    finally:
        app.dependency_overrides.clear()
        eng.dispose()
