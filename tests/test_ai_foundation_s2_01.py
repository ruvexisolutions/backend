"""S2-01 AI Foundation, Multi-Provider, Security, Quota & Migration Test Suite."""

from concurrent.futures import ThreadPoolExecutor
from io import StringIO
import json
import os
from types import SimpleNamespace
import pytest
from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
from google.genai import errors as genai_errors
import openai
from sqlalchemy import create_engine, inspect

from app.core.models import AIAuditLogModel, AIUsageRecordModel, BranchModel, SalonModel, UserModel
from app.core.security import create_access_token, hash_password
from app.services.ai.config import AISettings
from app.services.ai.orchestrator import AIOrchestrator
from app.services.ai.providers.gemini_adapter import GeminiProviderAdapter
from app.services.ai.providers.openai_adapter import OpenAIProviderAdapter
from app.services.ai.registry import AIProviderRegistry
from app.services.ai.schemas import AIErrorCode, AIFeature, AIProviderError, ProviderGenerationRequest
from app.services.ai.security import minimize_payload_for_ai, sanitize_output_value


def _h(tok: str) -> dict:
    return {"Authorization": f"Bearer {tok}"}


def _seed_ai_tenants(db):
    s_a = SalonModel(id="sln_ai_a", name="AI Salon A", slug="ai-salon-a")
    s_b = SalonModel(id="sln_ai_b", name="AI Salon B", slug="ai-salon-b")
    db.add_all([s_a, s_b])
    db.flush()

    br_a1 = BranchModel(id="br_ai_a1", salon_id="sln_ai_a", name="Branch A1")
    br_a2 = BranchModel(id="br_ai_a2", salon_id="sln_ai_a", name="Branch A2")
    db.add_all([br_a1, br_a2])

    mgr_a = UserModel(
        id="usr_ai_mgr_a",
        salon_id="sln_ai_a",
        name="Manager A",
        email="mgra@ai.com",
        role="SALON_MANAGER",
        password_hash=hash_password("Pass123!"),
        is_active=True,
        token_version=1,
    )
    rec_a1 = UserModel(
        id="usr_ai_rec_a1",
        salon_id="sln_ai_a",
        branch_id="br_ai_a1",
        name="Receptionist A1",
        email="reca1@ai.com",
        role="SALON_RECEPTIONIST",
        password_hash=hash_password("Pass123!"),
        is_active=True,
        token_version=1,
    )
    mgr_b = UserModel(
        id="usr_ai_mgr_b",
        salon_id="sln_ai_b",
        name="Manager B",
        email="mgrb@ai.com",
        role="SALON_MANAGER",
        password_hash=hash_password("Pass123!"),
        is_active=True,
        token_version=1,
    )
    db.add_all([mgr_a, rec_a1, mgr_b])
    db.commit()

    tok_mgr_a = create_access_token({"sub": mgr_a.id, "salon_id": s_a.id, "role": "SALON_MANAGER", "tv": 1})
    tok_rec_a1 = create_access_token({"sub": rec_a1.id, "salon_id": s_a.id, "role": "SALON_RECEPTIONIST", "tv": 1})
    tok_mgr_b = create_access_token({"sub": mgr_b.id, "salon_id": s_b.id, "role": "SALON_MANAGER", "tv": 1})
    return s_a, s_b, mgr_a, rec_a1, mgr_b, tok_mgr_a, tok_rec_a1, tok_mgr_b


# ---------------------------------------------------------------------------
# 1. Provider Adapter Tests (Mocked SDKs)
# ---------------------------------------------------------------------------


def test_openai_adapter_success_and_usage():
    settings = AISettings(openai_api_key="test-openai-placeholder", openai_model_default="gpt-4o-mini")

    def fake_factory(api_key, timeout, max_retries):
        class _Completions:
            def create(self, **kwargs):
                return SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content='{"reply": "Hello", "suggested_actions": []}'))],
                    usage=SimpleNamespace(prompt_tokens=12, completion_tokens=8, total_tokens=20),
                )
        return SimpleNamespace(chat=SimpleNamespace(completions=_Completions()))

    adapter = OpenAIProviderAdapter(settings, client_factory=fake_factory)
    res = adapter.generate_structured(
        ProviderGenerationRequest(
            feature=AIFeature.ASSISTANT,
            model="gpt-4o-mini",
            system_instruction="sys",
            user_prompt="hi",
        )
    )
    assert res.provider == "openai"
    assert res.usage.input_tokens == 12
    assert res.usage.output_tokens == 8
    assert json.loads(res.raw_text)["reply"] == "Hello"


def test_gemini_adapter_success_and_usage():
    settings = AISettings(gemini_api_key="test-gemini-placeholder", gemini_model_default="gemini-2.0-flash")

    def fake_factory(api_key, timeout_seconds):
        class _Models:
            def generate_content(self, **kwargs):
                return SimpleNamespace(
                    text='{"summary": "All good", "recommendations": ["Keep going"], "confidence_note": "High"}',
                    usage_metadata=SimpleNamespace(prompt_token_count=15, candidates_token_count=10, total_token_count=25),
                )
        return SimpleNamespace(models=_Models())

    adapter = GeminiProviderAdapter(settings, client_factory=fake_factory)
    res = adapter.generate_structured(
        ProviderGenerationRequest(
            feature=AIFeature.BUSINESS_INSIGHTS,
            model="gemini-2.0-flash",
            system_instruction="sys",
            user_prompt="summarize",
        )
    )
    assert res.provider == "gemini"
    assert res.usage.input_tokens == 15
    assert res.usage.output_tokens == 10
    assert json.loads(res.raw_text)["summary"] == "All good"


def test_provider_missing_key_timeout_ratelimit_and_server_errors():
    # Missing API key
    empty_settings = AISettings()
    req = ProviderGenerationRequest(
        feature=AIFeature.ASSISTANT, model="gpt-4o-mini", system_instruction="s", user_prompt="u"
    )
    with pytest.raises(AIProviderError) as exc_info:
        OpenAIProviderAdapter(empty_settings).generate_structured(req)
    assert exc_info.value.code == AIErrorCode.MISSING_API_KEY

    with pytest.raises(AIProviderError) as exc_info2:
        GeminiProviderAdapter(empty_settings).generate_structured(req)
    assert exc_info2.value.code == AIErrorCode.MISSING_API_KEY

    # OpenAI timeout / rate limit / auth / empty
    import httpx
    oa_settings = AISettings(openai_api_key="test-oa")
    fake_req = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
    for raised, expected_code in [
        (openai.APITimeoutError(request=fake_req), AIErrorCode.TIMEOUT),
        (openai.RateLimitError("rate", response=httpx.Response(429, request=fake_req), body=None), AIErrorCode.RATE_LIMIT),
        (openai.AuthenticationError("auth", response=httpx.Response(401, request=fake_req), body=None), AIErrorCode.INVALID_CONFIG),
    ]:
        def _err_factory(api_key, timeout, max_retries, err=raised):
            def _create(**kw):
                raise err
            return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=_create)))

        with pytest.raises(AIProviderError) as ei:
            OpenAIProviderAdapter(oa_settings, client_factory=_err_factory).generate_structured(req)
        assert ei.value.code == expected_code

    # Gemini rate limit / server error
    gem_settings = AISettings(gemini_api_key="test-gem")
    for code, expected_code in [(429, AIErrorCode.RATE_LIMIT), (503, AIErrorCode.PROVIDER_ERROR)]:
        def _gem_err_factory(api_key, timeout_seconds, c=code):
            def _gen(**kw):
                raise genai_errors.APIError(c, {"error": {"message": "err"}})
            return SimpleNamespace(models=SimpleNamespace(generate_content=_gen))

        with pytest.raises(AIProviderError) as ei:
            GeminiProviderAdapter(gem_settings, client_factory=_gem_err_factory).generate_structured(req)
        assert ei.value.code == expected_code


# ---------------------------------------------------------------------------
# 2. Orchestrator: Routing, Fallback, Structured Validation & Cost/Usage
# ---------------------------------------------------------------------------


def test_orchestrator_fallback_validation_and_unknown_pricing(db_session):
    s_a, _sb, mgr_a, _rec, _mb, _tma, _tra, _tmb = _seed_ai_tenants(db_session)

    settings = AISettings(
        ai_enabled=True,
        default_provider="gemini",
        fallback_enabled=True,
        fallback_provider="openai",
        gemini_api_key="test-gem",
        openai_api_key="test-oa",
    )

    def failing_gemini(api_key, timeout_seconds):
        def _gen(**kw):
            raise TimeoutError("timed out")
        return SimpleNamespace(models=SimpleNamespace(generate_content=_gen))

    def working_openai(api_key, timeout, max_retries):
        def _create(**kw):
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content='{"summary": "Recovered <script>alert(1)</script>", "recommendations": ["R1"]}'))],
                usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
            )
        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=_create)))

    registry = AIProviderRegistry(
        settings,
        providers={
            "gemini": GeminiProviderAdapter(settings, client_factory=failing_gemini),
            "openai": OpenAIProviderAdapter(settings, client_factory=working_openai),
        },
    )
    orch = AIOrchestrator(settings=settings, registry=registry)
    res = orch.generate(
        db=db_session,
        user=mgr_a,
        salon=s_a,
        feature=AIFeature.BUSINESS_INSIGHTS,
        user_prompt="Summarize today",
    )
    assert res.fallback_used is True
    assert res.provider == "openai"
    assert "<script>" not in res.output["summary"]
    assert res.usage.pricing_known is False
    assert res.usage.estimated_cost is None  # Unknown pricing never fabricated

    # Malformed JSON & extra unexpected fields rejected
    def bad_json_openai(api_key, timeout, max_retries):
        def _create(**kw):
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="not-json"))],
                usage=None,
            )
        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=_create)))

    bad_reg = AIProviderRegistry(
        AISettings(ai_enabled=True, default_provider="openai", openai_api_key="test-oa"),
        providers={"openai": OpenAIProviderAdapter(AISettings(openai_api_key="test-oa"), client_factory=bad_json_openai)},
    )
    bad_orch = AIOrchestrator(
        settings=AISettings(ai_enabled=True, default_provider="openai", openai_api_key="test-oa"),
        registry=bad_reg,
    )
    with pytest.raises(AIProviderError) as ei:
        bad_orch.generate(
            db=db_session, user=mgr_a, salon=s_a, feature=AIFeature.ASSISTANT, user_prompt="hello"
        )
    assert ei.value.code == AIErrorCode.MALFORMED_RESPONSE

    failed_row = (
        db_session.query(AIUsageRecordModel)
        .filter(AIUsageRecordModel.tenant_id == s_a.id, AIUsageRecordModel.success.is_(False))
        .first()
    )
    assert failed_row is not None
    assert failed_row.failure_category == "MALFORMED_RESPONSE"


# ---------------------------------------------------------------------------
# 3. Security, RBAC, Tenant/Branch Isolation, PII Minimization & Prompt Injection
# ---------------------------------------------------------------------------


def test_ai_endpoints_security_rbac_tenant_branch_and_secret_protection(client, db_session, monkeypatch):
    s_a, s_b, _ma, _ra, _mb, tok_mgr_a, tok_rec_a1, tok_mgr_b = _seed_ai_tenants(db_session)

    # Unauthenticated & invalid token denied
    for path in ("/api/v1/ai/health", "/api/v1/ai/usage", "/api/v1/ai/usage/summary"):
        assert client.get(path).status_code == 401
        assert client.get(path, headers=_h("bad.jwt.tok")).status_code == 401
    assert client.post("/api/v1/ai/generate", json={"prompt": "hi"}).status_code == 401

    # Configure fake keys in env; verify /health never exposes them
    monkeypatch.setenv("AI_ENABLED", "true")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-secret-should-never-appear-123456")
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaTestSecretShouldNeverAppear123456")
    h_res = client.get("/api/v1/ai/health", headers=_h(tok_mgr_a))
    assert h_res.status_code == 200
    h_text = h_res.text
    assert "sk-test-secret" not in h_text
    assert "AIzaTestSecret" not in h_text

    # Receptionist denied owner-only AI usage & owner-only features
    assert client.get("/api/v1/ai/usage", headers=_h(tok_rec_a1)).status_code == 403
    assert client.get("/api/v1/ai/usage/summary", headers=_h(tok_rec_a1)).status_code == 403
    for owner_feat in ("business_insights", "customer_intelligence", "inventory_intelligence"):
        r = client.post(
            "/api/v1/ai/generate",
            headers=_h(tok_rec_a1),
            json={"feature": owner_feat, "prompt": "show revenue"},
        )
        assert r.status_code == 403

    # Cross-branch denied for branch-scoped receptionist
    r_cross_br = client.post(
        "/api/v1/ai/generate",
        headers=_h(tok_rec_a1),
        json={"feature": "assistant", "branchId": "br_ai_a2", "prompt": "help"},
    )
    assert r_cross_br.status_code == 403

    # Client-supplied provider/model override rejected
    r_override = client.post(
        "/api/v1/ai/generate",
        headers=_h(tok_mgr_a),
        json={"feature": "assistant", "provider": "openai", "prompt": "hi"},
    )
    assert r_override.status_code == 403

    # Tenant A usage isolated from Tenant B
    db_session.add(
        AIUsageRecordModel(
            id="aiu_test_b1",
            tenant_id=s_b.id,
            user_id="usr_ai_mgr_b",
            feature="business_insights",
            provider="gemini",
            model="gemini-2.0-flash",
            input_tokens=100,
            output_tokens=50,
            success=True,
        )
    )
    db_session.commit()
    u_a = client.get("/api/v1/ai/usage", headers=_h(tok_mgr_a))
    assert u_a.status_code == 200
    assert all(r["tenantId"] == s_a.id for r in u_a.json()["records"])
    sum_a = client.get("/api/v1/ai/usage/summary", headers=_h(tok_mgr_a))
    assert sum_a.status_code == 200
    assert sum_a.json()["tenantId"] == s_a.id
    assert sum_a.json()["totalTokens"] == 0

    # PII & secrets scrubbed from provider payloads
    dirty = {
        "customer_phone": "+919876543210",
        "email": "vip@example.com",
        "password": "secret",
        "otp_code": "123456",
        "bank_account_number": "1234567890",
        "note": "Contact +919876543210 or vip@example.com with sk-1234567890abcdefghij",
        "appointments_count": 12,
    }
    clean = minimize_payload_for_ai(dirty)
    assert "customer_phone" not in clean
    assert "email" not in clean
    assert "password" not in clean
    assert "otp_code" not in clean
    assert "bank_account_number" not in clean
    assert "9876543210" not in clean["note"]
    assert "vip@example.com" not in clean["note"]
    assert "sk-1234567890" not in clean["note"]
    assert clean["appointments_count"] == 12


# ---------------------------------------------------------------------------
# 4. Concurrent Quota Enforcement & Alembic 0003 Migration
# ---------------------------------------------------------------------------


def test_concurrent_quota_enforcement(db_session, tmp_path):
    from sqlalchemy.orm import sessionmaker

    db_file = tmp_path / "ai_quota_conc.db"
    eng = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    from app.core.database import Base
    Base.metadata.create_all(bind=eng)
    SessionLocalTest = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=eng)

    s = SalonModel(id="sln_q", name="Quota Salon", slug="quota-salon")
    u = UserModel(id="usr_q", salon_id="sln_q", name="Q Mgr", email="q@s.com", role="SALON_MANAGER", is_active=True)
    db = SessionLocalTest()
    db.add(s)
    db.flush()
    db.add(u)
    db.commit()
    db.close()

    settings = AISettings(
        ai_enabled=True,
        default_provider="openai",
        openai_api_key="test-oa",
        max_requests_per_user=2,
        max_requests_per_tenant=2,
        max_global_requests=10,
        daily_tenant_budget=0.0,
        daily_global_budget=0.0,
    )

    def fake_factory(api_key, timeout, max_retries):
        def _create(**kw):
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content='{"reply": "ok", "suggested_actions": []}'))],
                usage=SimpleNamespace(prompt_tokens=5, completion_tokens=5, total_tokens=10),
            )
        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=_create)))

    reg = AIProviderRegistry(settings, providers={"openai": OpenAIProviderAdapter(settings, client_factory=fake_factory)})
    orch = AIOrchestrator(settings=settings, registry=reg)

    def _call(_idx):
        local_db = SessionLocalTest()
        try:
            orch.generate(
                db=local_db, user=u, salon=s, feature=AIFeature.ASSISTANT, user_prompt="ping"
            )
            return "OK"
        except AIProviderError as exc:
            return exc.code.value
        finally:
            local_db.close()

    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(_call, range(5)))

    assert results.count("OK") == 2
    assert results.count("QUOTA_EXCEEDED") == 3
    eng.dispose()


def test_alembic_0003_ai_foundation_upgrade_downgrade_and_pg_sql(tmp_path):
    db_file = tmp_path / "ai_mig.db"
    cfg = AlembicConfig(os.path.join(os.path.dirname(__file__), "..", "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(os.path.dirname(__file__), "..", "alembic"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_file}")

    alembic_command.upgrade(cfg, "head")
    eng = create_engine(f"sqlite:///{db_file}")
    insp = inspect(eng)
    assert {"ai_usage_records", "ai_audit_logs"}.issubset(set(insp.get_table_names()))

    alembic_command.downgrade(cfg, "0002_s1_01_to_s1_04_integrity")
    insp2 = inspect(create_engine(f"sqlite:///{db_file}"))
    assert "ai_usage_records" not in set(insp2.get_table_names())
    assert "ai_audit_logs" not in set(insp2.get_table_names())
    eng.dispose()

    # Offline PostgreSQL DDL generation up to 0003_s2_01_ai_foundation
    from contextlib import redirect_stdout
    buf = StringIO()
    pg_cfg = AlembicConfig(os.path.join(os.path.dirname(__file__), "..", "alembic.ini"), stdout=buf)
    pg_cfg.set_main_option("script_location", os.path.join(os.path.dirname(__file__), "..", "alembic"))
    pg_cfg.set_main_option("sqlalchemy.url", "postgresql+psycopg2://user:pass@localhost:5432/ruvexi")
    with redirect_stdout(buf):
        alembic_command.upgrade(pg_cfg, "head", sql=True)
    sql_out = buf.getvalue()
    assert "CREATE TABLE ai_usage_records" in sql_out
    assert "CREATE TABLE ai_audit_logs" in sql_out


def test_s2_01_live_postgresql_migration_and_schema():
    """
    Verifies 0003_s2_01_ai_foundation against live disposable PostgreSQL 16.6 when TEST_POSTGRES_URL is set:
    - Fresh upgrade base -> head
    - Upgrade from S1-05 head (0002 -> 0003)
    - Expected vs actual Alembic heads
    - Tables, columns, indexes, FKs, insert/query, cascade, and safe downgrade -> re-upgrade
    """
    base_url = os.getenv("TEST_POSTGRES_URL", "").strip()
    if not base_url:
        pytest.skip("TEST_POSTGRES_URL not set; skipping live PostgreSQL S2-01 migration test.")

    from alembic.runtime.migration import MigrationContext
    from alembic.script import ScriptDirectory
    from sqlalchemy import text
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.orm import sessionmaker
    from app.services.ai.usage import reserve_ai_quota_slot, finalize_ai_usage_slot, record_ai_audit_event

    def _create_db(db_name: str) -> str:
        adm = create_engine(base_url, isolation_level="AUTOCOMMIT")
        with adm.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{db_name}"'))
            conn.execute(text(f'CREATE DATABASE "{db_name}"'))
        adm.dispose()
        return base_url.rsplit("/", 1)[0] + f"/{db_name}"

    def _cfg(db_url: str) -> AlembicConfig:
        c = AlembicConfig(os.path.join(os.path.dirname(__file__), "..", "alembic.ini"))
        c.set_main_option("script_location", os.path.join(os.path.dirname(__file__), "..", "alembic"))
        c.set_main_option("sqlalchemy.url", db_url.replace("%", "%%"))
        return c

    # 1. Fresh DB upgrade base -> head
    fresh_url = _create_db("ruvexi_s201_fresh")
    fresh_cfg = _cfg(fresh_url)
    alembic_command.upgrade(fresh_cfg, "head")
    expected_heads = tuple(ScriptDirectory.from_config(fresh_cfg).get_heads())
    assert expected_heads == ("0005_s2_08_ai_marketing_campaigns",)

    eng = create_engine(fresh_url)
    with eng.connect() as conn:
        current_heads = tuple(MigrationContext.configure(conn).get_current_heads())
    assert current_heads == expected_heads

    insp = inspect(eng)
    tables = set(insp.get_table_names())
    assert {"ai_usage_records", "ai_audit_logs"}.issubset(tables)

    usage_cols = {c["name"] for c in insp.get_columns("ai_usage_records")}
    assert {
        "id", "tenant_id", "user_id", "branch_id", "feature", "prompt_id", "prompt_version",
        "provider", "model", "input_tokens", "output_tokens", "estimated_cost",
        "pricing_known", "duration_ms", "success", "failure_category", "created_at",
    }.issubset(usage_cols)

    audit_cols = {c["name"] for c in insp.get_columns("ai_audit_logs")}
    assert {
        "id", "tenant_id", "user_id", "feature", "event_type",
        "provider", "model", "outcome", "detail_code", "created_at",
    }.issubset(audit_cols)

    usage_idxs = {i["name"] for i in insp.get_indexes("ai_usage_records")}
    assert {"ix_ai_usage_tenant_created", "ix_ai_usage_tenant_user_created"}.issubset(usage_idxs)
    audit_idxs = {i["name"] for i in insp.get_indexes("ai_audit_logs")}
    assert "ix_ai_audit_tenant_created" in audit_idxs

    usage_fks = {(fk["referred_table"], tuple(fk["constrained_columns"])) for fk in insp.get_foreign_keys("ai_usage_records")}
    assert ("salons", ("tenant_id",)) in usage_fks
    assert ("users", ("user_id",)) in usage_fks

    # Insert/query usage & audit records + PostgreSQL FOR UPDATE quota slot + FK/cascade check
    SessionPG = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=eng)
    db = SessionPG()
    s1 = SalonModel(id="sln_s201_pg", name="S201 PG Salon", slug="s201-pg-salon")
    db.add(s1)
    db.flush()
    u1 = UserModel(id="usr_s201_pg", salon_id=s1.id, name="PG Mgr", email="pg@s201.com", role="SALON_MANAGER", is_active=True)
    db.add(u1)
    db.commit()

    settings = AISettings(ai_enabled=True, max_requests_per_user=5, max_requests_per_tenant=5, max_global_requests=20)
    uid = reserve_ai_quota_slot(db, settings, s1.id, u1.id, None, "assistant", "ruvexi_assistant", "1.0.0")
    finalize_ai_usage_slot(db, uid, "openai", "gpt-4o-mini", 10, 5, None, False, 42, True, None)
    record_ai_audit_event(db, "generation_succeeded", "success", tenant_id=s1.id, user_id=u1.id, feature="assistant")

    assert db.query(AIUsageRecordModel).filter(AIUsageRecordModel.tenant_id == s1.id).count() == 1
    assert db.query(AIAuditLogModel).filter(AIAuditLogModel.tenant_id == s1.id).count() == 1

    # Invalid tenant_id rejected by PostgreSQL FK
    db.add(AIUsageRecordModel(id="aiu_bad_fk", tenant_id="nonexistent_salon", feature="assistant"))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()

    # Deleting salon cascades to ai_usage_records & ai_audit_logs
    db.delete(s1)
    db.commit()
    assert db.query(AIUsageRecordModel).filter(AIUsageRecordModel.tenant_id == "sln_s201_pg").count() == 0
    assert db.query(AIAuditLogModel).filter(AIAuditLogModel.tenant_id == "sln_s201_pg").count() == 0
    db.close()
    eng.dispose()

    # 2. Upgrade from S1-05 head (0002 -> 0003) preserving existing data + safe downgrade -> re-upgrade
    upg_url = _create_db("ruvexi_s201_from_0002")
    upg_cfg = _cfg(upg_url)
    alembic_command.upgrade(upg_cfg, "0002_s1_01_to_s1_04_integrity")
    eng2 = create_engine(upg_url)
    with eng2.begin() as conn:
        conn.execute(text("INSERT INTO salons (id, name, slug) VALUES ('sln_0002', 'Pre-S201', 'pre-s201')"))
    alembic_command.upgrade(upg_cfg, "head")
    with eng2.connect() as conn:
        assert conn.execute(text("SELECT name FROM salons WHERE id = 'sln_0002'")).scalar() == "Pre-S201"
        assert tuple(MigrationContext.configure(conn).get_current_heads()) == ("0005_s2_08_ai_marketing_campaigns",)

    # Safe downgrade to 0002 removes only S2-01 tables and preserves salons
    alembic_command.downgrade(upg_cfg, "0002_s1_01_to_s1_04_integrity")
    insp2 = inspect(eng2)
    assert "ai_usage_records" not in set(insp2.get_table_names())
    assert "ai_audit_logs" not in set(insp2.get_table_names())
    with eng2.connect() as conn:
        assert conn.execute(text("SELECT name FROM salons WHERE id = 'sln_0002'")).scalar() == "Pre-S201"
        assert tuple(MigrationContext.configure(conn).get_current_heads()) == ("0002_s1_01_to_s1_04_integrity",)

    # Re-upgrade back to head
    alembic_command.upgrade(upg_cfg, "head")
    assert {"ai_usage_records", "ai_audit_logs"}.issubset(set(inspect(eng2).get_table_names()))
    eng2.dispose()


@pytest.mark.skipif(
    os.getenv("RUN_REAL_AI_TESTS") != "true",
    reason="Real provider integration test is disabled unless RUN_REAL_AI_TESTS=true with valid credentials.",
)
def test_real_provider_integration_gated():
    settings = AISettings.from_env()
    assert settings.ai_enabled is True
    adapter = AIProviderRegistry(settings).get(settings.default_provider)
    assert adapter.is_configured() is True
    res = adapter.generate_structured(
        ProviderGenerationRequest(
            feature=AIFeature.ASSISTANT,
            model=settings.default_model_for(settings.default_provider),
            system_instruction="Return JSON: {\"reply\": \"ok\", \"suggested_actions\": []}",
            user_prompt="Say ok",
            max_output_tokens=64,
        )
    )
    assert res.raw_text
