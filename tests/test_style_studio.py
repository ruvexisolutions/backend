"""Tests for RUVEXI AI Style Studio (sessions, Redis jobs/quotas, TryItOn adapter, privacy, entitlement)."""

import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import os
import struct
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import zlib

import httpx
import pytest
from starlette.requests import Request

from app.core.models import AppointmentModel, SalonModel
from app.services.style_studio.config import StyleStudioSettings
from app.services.style_studio.recommendation_engine import estimate_face_shape_from_metrics
from app.services.style_studio.schemas import FaceMetricsInput
from app.services.style_studio.security import extract_trusted_client_ip


class _InMemoryRedisDouble:
    """Thread-safe Redis test double for unit tests when TEST_REDIS_URL is not set."""

    def __init__(self):
        self._lock = threading.Lock()
        self._data = {}
        self._exp = {}
        self._zsets = {}

    def _purge(self, key: str) -> None:
        exp = self._exp.get(key)
        if exp is not None and time.monotonic() >= exp:
            self._data.pop(key, None)
            self._exp.pop(key, None)
            self._zsets.pop(key, None)

    def ping(self) -> bool:
        return True

    def get(self, key: str):
        with self._lock:
            self._purge(key)
            return self._data.get(key)

    def set(self, key: str, value: str, ex: int | None = None):
        with self._lock:
            self._data[key] = value
            if ex is not None:
                self._exp[key] = time.monotonic() + ex

    def incr(self, key: str) -> int:
        with self._lock:
            self._purge(key)
            val = int(self._data.get(key, 0)) + 1
            self._data[key] = str(val)
            return val

    def expire(self, key: str, seconds: int) -> None:
        with self._lock:
            if key in self._data:
                self._exp[key] = time.monotonic() + seconds

    def zrem(self, key: str, member: str) -> int:
        with self._lock:
            zset = self._zsets.get(key, {})
            return 1 if zset.pop(member, None) is not None else 0

    def zcard(self, key: str) -> int:
        with self._lock:
            self._purge(key)
            return len(self._zsets.get(key, {}))

    def eval(self, _script: str, _numkeys: int, *args):
        sess_key, salon_key, plat_key, prov_submit_key, prov_conc_key = args[0], args[1], args[2], args[3], args[4]
        sess_max, sess_ttl = int(args[5]), int(args[6])
        salon_max, salon_ttl = int(args[7]), int(args[8])
        plat_max, plat_ttl = int(args[9]), int(args[10])
        prov_submit_max, prov_submit_ttl = int(args[11]), int(args[12])
        prov_conc_max, prov_conc_ttl = int(args[13]), int(args[14])
        now_ts, reservation_id, now_ms = int(args[15]), str(args[16]), int(args[17])
        with self._lock:
            for k in (sess_key, salon_key, plat_key, prov_submit_key, prov_conc_key):
                self._purge(k)
            zset = self._zsets.setdefault(prov_conc_key, {})
            expired = [m for m, sc in zset.items() if sc <= now_ts]
            for m in expired:
                zset.pop(m, None)

            sub_zset = self._zsets.setdefault(prov_submit_key, {})
            sub_cutoff = now_ms - (prov_submit_ttl * 1000)
            sub_expired = [m for m, sc in sub_zset.items() if sc <= sub_cutoff]
            for m in sub_expired:
                sub_zset.pop(m, None)

            if int(self._data.get(sess_key, 0)) >= sess_max:
                return [0, "session_quota"]
            if int(self._data.get(salon_key, 0)) >= salon_max:
                return [0, "salon_quota"]
            if int(self._data.get(plat_key, 0)) >= plat_max:
                return [0, "platform_budget"]
            if len(sub_zset) >= prov_submit_max:
                return [0, "provider_submit_limit"]
            if len(zset) >= prov_conc_max:
                return [0, "provider_concurrency_limit"]

            for k, ttl in (
                (sess_key, sess_ttl),
                (salon_key, salon_ttl),
                (plat_key, plat_ttl),
            ):
                val = int(self._data.get(k, 0)) + 1
                self._data[k] = str(val)
                if val == 1:
                    self._exp[k] = time.monotonic() + ttl
            sub_zset[reservation_id] = now_ms
            self._exp[prov_submit_key] = time.monotonic() + prov_submit_ttl + 60
            zset[reservation_id] = now_ts + prov_conc_ttl
            self._exp[prov_conc_key] = time.monotonic() + prov_conc_ttl + 60
            return [1, self._data[plat_key]]


def _make_valid_png_data_url(width: int = 320, height: int = 320) -> str:
    def _chunk(chunk_type: bytes, data: bytes) -> bytes:
        c = chunk_type + data
        return struct.pack(">I", len(data)) + c + struct.pack(">I", zlib.crc32(c) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw_row = b"\x00" + (b"\x80\x80\x80" * width)
    idat = zlib.compress(raw_row * min(height, 4))
    png_bytes = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")
    return "data:image/png;base64," + base64.b64encode(png_bytes).decode("ascii")


def _issue_session(client, slug: str) -> str:
    res = client.post(
        f"/api/v1/public/salons/{slug}/style-studio/session",
        json={"consent_accepted": True},
    )
    assert res.status_code == 200
    assert res.headers.get("cache-control") == "no-store"
    return res.json()["session_token"]


def test_style_studio_disabled_fails_closed(client, seed_test_data, monkeypatch):
    monkeypatch.setenv("STYLE_STUDIO_ENABLED", "false")
    slug = seed_test_data["salon_a"].slug

    assert client.get(f"/api/v1/public/salons/{slug}/style-studio/catalog").status_code == 503
    assert client.post(f"/api/v1/public/salons/{slug}/style-studio/session", json={"consent_accepted": True}).status_code == 503
    assert client.post(f"/api/v1/public/salons/{slug}/style-studio/recommendations", json={"face_shape": "oval"}).status_code == 503
    assert client.post(
        f"/api/v1/public/salons/{slug}/style-studio/try-on",
        json={"haircut_id": "BobCut", "face_image_base64": _make_valid_png_data_url(), "consent_accepted": True},
    ).status_code == 503
    assert client.get(f"/api/v1/public/salons/{slug}/style-studio/try-on/styjob_fake").status_code == 503


def test_style_studio_respects_entitlement_expired_and_suspended(client, db_session, seed_test_data, monkeypatch):
    monkeypatch.setenv("STYLE_STUDIO_ENABLED", "true")
    monkeypatch.setenv("ENFORCE_SUBSCRIPTION_GATING", "true")

    salon_a = db_session.query(SalonModel).filter(SalonModel.id == seed_test_data["salon_a"].id).first()
    salon_a.subscription_status = "trial"
    salon_a.trial_ends_at = datetime.utcnow() - timedelta(hours=1)

    salon_b = db_session.query(SalonModel).filter(SalonModel.id == seed_test_data["salon_b"].id).first()
    salon_b.subscription_status = "suspended"
    db_session.commit()

    assert client.get(f"/api/v1/public/salons/{salon_a.slug}/style-studio/catalog").status_code == 402
    assert client.get(f"/api/v1/public/salons/{salon_b.slug}/style-studio/catalog").status_code == 403


def test_redis_outage_fails_closed(client, seed_test_data, monkeypatch):
    monkeypatch.setenv("STYLE_STUDIO_ENABLED", "true")
    monkeypatch.setenv("TRYITON_API_KEY", "tryiton_secret_test_key")
    monkeypatch.setenv("STYLE_STUDIO_REDIS_URL", "")
    monkeypatch.setenv("REDIS_URL", "")
    monkeypatch.setenv("TEST_REDIS_URL", "")
    slug = seed_test_data["salon_a"].slug

    assert client.post(f"/api/v1/public/salons/{slug}/style-studio/session", json={"consent_accepted": True}).status_code == 503
    assert client.post(f"/api/v1/public/salons/{slug}/style-studio/recommendations", json={"face_shape": "oval"}).status_code == 503


def test_trusted_proxy_ip_extraction():
    settings = StyleStudioSettings(trusted_proxies=("10.0.0.1",))
    # Untrusted peer cannot spoof X-Forwarded-For
    req_untrusted = Request(
        {
            "type": "http",
            "client": ("203.0.113.5", 1234),
            "headers": [(b"x-forwarded-for", b"1.2.3.4")],
        }
    )
    assert extract_trusted_client_ip(req_untrusted, settings) == "203.0.113.5"

    # Trusted proxy uses rightmost non-proxy hop
    req_trusted = Request(
        {
            "type": "http",
            "client": ("10.0.0.1", 1234),
            "headers": [(b"x-forwarded-for", b"9.9.9.9, 198.51.100.7, 10.0.0.1")],
        }
    )
    assert extract_trusted_client_ip(req_trusted, settings) == "198.51.100.7"


def test_face_shape_geometry_and_recommendations(client, seed_test_data, monkeypatch):
    fake_redis = _InMemoryRedisDouble()
    monkeypatch.setenv("STYLE_STUDIO_ENABLED", "true")
    monkeypatch.delenv("TRYITON_API_KEY", raising=False)
    slug = seed_test_data["salon_a"].slug

    with patch("app.services.style_studio.security.get_redis_client", return_value=fake_redis):
        assert estimate_face_shape_from_metrics(FaceMetricsInput(face_length_to_width=1.60, jaw_to_cheekbone_ratio=0.80, forehead_to_cheekbone_ratio=0.85)) == "oblong"
        assert estimate_face_shape_from_metrics(FaceMetricsInput(face_length_to_width=1.10, jaw_to_cheekbone_ratio=0.85, forehead_to_cheekbone_ratio=0.85)) == "round"
        assert estimate_face_shape_from_metrics(FaceMetricsInput(face_length_to_width=1.10, jaw_to_cheekbone_ratio=0.92, forehead_to_cheekbone_ratio=0.94)) == "square"
        assert estimate_face_shape_from_metrics(FaceMetricsInput(face_length_to_width=1.30, jaw_to_cheekbone_ratio=0.72, forehead_to_cheekbone_ratio=0.98)) == "heart"
        assert estimate_face_shape_from_metrics(FaceMetricsInput(face_length_to_width=1.30, jaw_to_cheekbone_ratio=0.78, forehead_to_cheekbone_ratio=0.80)) == "diamond"
        assert estimate_face_shape_from_metrics(FaceMetricsInput(face_length_to_width=1.32, jaw_to_cheekbone_ratio=0.84, forehead_to_cheekbone_ratio=0.90)) == "oval"

        rec_res = client.post(
            f"/api/v1/public/salons/{slug}/style-studio/recommendations",
            json={"face_shape": "square", "preferred_length": "medium", "maintenance": "low", "hair_color": "Copper", "limit": 6},
        )
        assert rec_res.status_code == 200
        body = rec_res.json()
        assert body["estimated_face_shape"] == "square"
        assert len(body["recommendations"]) >= 1
        assert all(r["recommended_length"] == "medium" for r in body["recommendations"])
        assert all(r["maintenance_level"] == "low" for r in body["recommendations"])

        empty_res = client.post(
            f"/api/v1/public/salons/{slug}/style-studio/recommendations",
            json={"face_shape": "oval", "preferred_length": "short", "category_filter": "Long & Flowing"},
        )
        assert empty_res.status_code == 200
        assert empty_res.json()["recommendations"] == []


def test_session_binding_image_validation_and_provider_errors(client, seed_test_data, monkeypatch):
    fake_redis = _InMemoryRedisDouble()
    monkeypatch.setenv("STYLE_STUDIO_ENABLED", "true")
    monkeypatch.setenv("STYLE_STUDIO_SESSION_SECRET", "style_studio_test_secret_at_least_32_bytes_long")
    monkeypatch.setenv("TRYITON_API_KEY", "tryiton_secret_test_key_never_leak")
    slug_a = seed_test_data["salon_a"].slug
    slug_b = seed_test_data["salon_b"].slug

    with patch("app.services.style_studio.security.get_redis_client", return_value=fake_redis):
        tok_a = _issue_session(client, slug_a)

        # Client-invented arbitrary session ID rejected
        bad_sess = client.post(
            f"/api/v1/public/salons/{slug_a}/style-studio/try-on",
            headers={"X-Style-Studio-Session": "client_forged_session_123"},
            json={"haircut_id": "BobCut", "face_image_base64": _make_valid_png_data_url(), "consent_accepted": True},
        )
        assert bad_sess.status_code == 401

        # Cross-salon session token rejected
        cross_sess = client.post(
            f"/api/v1/public/salons/{slug_b}/style-studio/try-on",
            headers={"X-Style-Studio-Session": tok_a},
            json={"haircut_id": "BobCut", "face_image_base64": _make_valid_png_data_url(), "consent_accepted": True},
        )
        assert cross_sess.status_code == 403

        # SSRF URL rejected
        ssrf = client.post(
            f"/api/v1/public/salons/{slug_a}/style-studio/try-on",
            headers={"X-Style-Studio-Session": tok_a},
            json={"haircut_id": "BobCut", "face_image_base64": "https://evil.example.com/face.png", "consent_accepted": True},
        )
        assert ssrf.status_code == 400

        # OutOfCredits (429 with error.name == "OutOfCredits") -> 503
        mock_ooc = MagicMock(status_code=429, content=b'{"ok":false,"error":{"name":"OutOfCredits"}}')
        mock_ooc.json.return_value = {"ok": False, "error": {"name": "OutOfCredits", "message": "No credits"}}
        with patch("app.services.style_studio.providers.tryiton_adapter.httpx.AsyncClient") as mock_cls:
            inst = AsyncMock()
            inst.post = AsyncMock(return_value=mock_ooc)
            mock_cls.return_value.__aenter__.return_value = inst
            ooc_res = client.post(
                f"/api/v1/public/salons/{slug_a}/style-studio/try-on",
                headers={"X-Style-Studio-Session": tok_a},
                json={"haircut_id": "BobCut", "face_image_base64": _make_valid_png_data_url(), "consent_accepted": True},
            )
            assert ooc_res.status_code == 503
            assert "credits exhausted" in ooc_res.json()["detail"].lower()

        # RateLimitExceeded -> 429
        tok_a2 = _issue_session(client, slug_a)
        mock_rl = MagicMock(status_code=429, content=b'{"ok":false,"error":{"name":"RateLimitExceeded"}}')
        mock_rl.json.return_value = {"ok": False, "error": {"name": "RateLimitExceeded"}}
        with patch("app.services.style_studio.providers.tryiton_adapter.httpx.AsyncClient") as mock_cls:
            inst = AsyncMock()
            inst.post = AsyncMock(return_value=mock_rl)
            mock_cls.return_value.__aenter__.return_value = inst
            rl_res = client.post(
                f"/api/v1/public/salons/{slug_a}/style-studio/try-on",
                headers={"X-Style-Studio-Session": tok_a2},
                json={"haircut_id": "BobCut", "face_image_base64": _make_valid_png_data_url(), "consent_accepted": True},
            )
            assert rl_res.status_code == 429


def test_tryon_lifecycle_and_untrusted_result_url_rejected(client, seed_test_data, monkeypatch):
    fake_redis = _InMemoryRedisDouble()
    monkeypatch.setenv("STYLE_STUDIO_ENABLED", "true")
    monkeypatch.setenv("STYLE_STUDIO_SESSION_SECRET", "style_studio_test_secret_at_least_32_bytes_long")
    monkeypatch.setenv("TRYITON_API_KEY", "tryiton_secret_test_key_never_leak")
    slug_a = seed_test_data["salon_a"].slug
    valid_png = _make_valid_png_data_url()

    with patch("app.services.style_studio.security.get_redis_client", return_value=fake_redis):
        tok_a1 = _issue_session(client, slug_a)
        tok_a2 = _issue_session(client, slug_a)

        mock_post_201 = MagicMock(status_code=201, content=b'{"jobId":"prov_201"}')
        mock_post_201.json.return_value = {"jobId": "prov_201", "status": "pending"}
        mock_get_bad_url = MagicMock(status_code=200, content=b'{}')
        mock_get_bad_url.json.return_value = {"status": "completed", "output": ["https://evil.example.com/steal.png"]}
        mock_get_ok = MagicMock(status_code=200, content=b'{}')
        mock_get_ok.json.return_value = {"status": "completed", "output": ["https://cdn.tryiton.now/res_1.png"]}

        with patch("app.services.style_studio.providers.tryiton_adapter.httpx.AsyncClient") as mock_cls:
            inst = AsyncMock()
            inst.post = AsyncMock(return_value=mock_post_201)
            inst.get = AsyncMock(side_effect=[mock_get_bad_url, mock_get_ok])
            mock_cls.return_value.__aenter__.return_value = inst

            sub = client.post(
                f"/api/v1/public/salons/{slug_a}/style-studio/try-on",
                headers={"X-Style-Studio-Session": tok_a1},
                json={"haircut_id": "BobCut", "face_image_base64": valid_png, "consent_accepted": True},
            )
            assert sub.status_code == 200
            job_id = sub.json()["job_id"]

            # Different session at same salon cannot access job -> 404
            assert client.get(
                f"/api/v1/public/salons/{slug_a}/style-studio/try-on/{job_id}",
                headers={"X-Style-Studio-Session": tok_a2},
            ).status_code == 404

            # Untrusted result host rejected -> 502
            assert client.get(
                f"/api/v1/public/salons/{slug_a}/style-studio/try-on/{job_id}",
                headers={"X-Style-Studio-Session": tok_a1},
            ).status_code == 502

            # Approved cdn.tryiton.now HTTPS URL accepted -> 200
            ok_poll = client.get(
                f"/api/v1/public/salons/{slug_a}/style-studio/try-on/{job_id}",
                headers={"X-Style-Studio-Session": tok_a1},
            )
            assert ok_poll.status_code == 200
            assert ok_poll.json()["result_image_url"] == "https://cdn.tryiton.now/res_1.png"


def _mp_reserve_quota_worker(redis_url: str, salon_id: str, session_id: str, out_queue) -> None:
    """Separate OS process worker used by live Redis CI tests to verify cross-process atomicity."""
    os.environ["STYLE_STUDIO_REDIS_URL"] = redis_url
    os.environ["STYLE_STUDIO_PROVIDER_SUBMIT_MAX"] = "3"
    os.environ["STYLE_STUDIO_PROVIDER_SUBMIT_WINDOW_SECONDS"] = "60"
    os.environ["STYLE_STUDIO_PROVIDER_MAX_CONCURRENT_JOBS"] = "2"
    os.environ["STYLE_STUDIO_MAX_TRYONS_PER_SESSION"] = "10"
    from fastapi import HTTPException
    from app.services.style_studio.security import enforce_and_increment_session_quota

    settings = StyleStudioSettings.from_env()
    try:
        res_id = enforce_and_increment_session_quota(salon_id, session_id, settings)
        out_queue.put(("ok", res_id))
    except HTTPException as exc:
        out_queue.put(("err", exc.status_code))


@pytest.mark.skipif(
    not os.getenv("TEST_REDIS_URL"),
    reason="TEST_REDIS_URL not set — skipping live Redis Style Studio test",
)
def test_style_studio_live_redis_jobs_quotas_and_concurrency(client, seed_test_data, monkeypatch):
    """Verifies real Redis job store, rolling-window submit limit, concurrency ZSET, and multi-process contention."""
    import multiprocessing
    import redis as redis_lib

    redis_url = os.environ["TEST_REDIS_URL"]
    r_raw = redis_lib.Redis.from_url(redis_url, decode_responses=True)
    for k in r_raw.keys("style_studio:*"):
        r_raw.delete(k)

    monkeypatch.setenv("STYLE_STUDIO_ENABLED", "true")
    monkeypatch.setenv("STYLE_STUDIO_SESSION_SECRET", "style_studio_test_secret_at_least_32_bytes_long")
    monkeypatch.setenv("TRYITON_API_KEY", "tryiton_secret_test_key")
    monkeypatch.setenv("STYLE_STUDIO_REDIS_URL", redis_url)
    monkeypatch.setenv("STYLE_STUDIO_MAX_TRYONS_PER_SESSION", "2")
    monkeypatch.setenv("STYLE_STUDIO_JOB_TTL_SECONDS", "60")
    monkeypatch.setenv("STYLE_STUDIO_PROVIDER_SUBMIT_MAX", "8")
    monkeypatch.setenv("STYLE_STUDIO_PROVIDER_MAX_CONCURRENT_JOBS", "3")

    slug_a = seed_test_data["salon_a"].slug
    slug_b = seed_test_data["salon_b"].slug
    valid_png = _make_valid_png_data_url()

    tok_a = _issue_session(client, slug_a)
    mock_post_201 = MagicMock(status_code=201, content=b'{"jobId":"redis_job_1"}')
    mock_post_201.json.return_value = {"jobId": "redis_job_1", "status": "pending"}
    mock_get_done = MagicMock(status_code=200, content=b'{}')
    mock_get_done.json.return_value = {"status": "completed", "output": ["https://cdn.tryiton.now/redis_ok.png"]}

    with patch("app.services.style_studio.providers.tryiton_adapter.httpx.AsyncClient") as mock_cls:
        inst = AsyncMock()
        inst.post = AsyncMock(return_value=mock_post_201)
        inst.get = AsyncMock(return_value=mock_get_done)
        mock_cls.return_value.__aenter__.return_value = inst

        def _submit(_idx):
            return client.post(
                f"/api/v1/public/salons/{slug_a}/style-studio/try-on",
                headers={"X-Style-Studio-Session": tok_a},
                json={"haircut_id": "BobCut", "face_image_base64": valid_png, "consent_accepted": True},
            )

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(_submit, range(4)))

        statuses = [r.status_code for r in results]
        assert statuses.count(200) == 2
        assert statuses.count(429) == 2

        job_id = next(r.json()["job_id"] for r in results if r.status_code == 200)
        assert client.get(
            f"/api/v1/public/salons/{slug_a}/style-studio/try-on/{job_id}",
            headers={"X-Style-Studio-Session": tok_a},
        ).status_code == 200
        # Cross-salon session token rejected with 403; valid Salon B session polling Salon A's job rejected with 404
        assert client.get(
            f"/api/v1/public/salons/{slug_b}/style-studio/try-on/{job_id}",
            headers={"X-Style-Studio-Session": tok_a},
        ).status_code == 403
        tok_b = _issue_session(client, slug_b)
        assert client.get(
            f"/api/v1/public/salons/{slug_b}/style-studio/try-on/{job_id}",
            headers={"X-Style-Studio-Session": tok_b},
        ).status_code == 404

    # Genuine multi-process contention against the same live Redis instance
    for k in r_raw.keys("style_studio:provider:*"):
        r_raw.delete(k)
    ctx = multiprocessing.get_context("spawn")
    q = ctx.Queue()
    procs = [
        ctx.Process(
            target=_mp_reserve_quota_worker,
            args=(redis_url, f"sln_mp_{i}", f"stysess_mp_{i}", q),
        )
        for i in range(4)
    ]
    for p in procs:
        p.start()
    for p in procs:
        p.join(timeout=15)
    mp_outcomes = [q.get(timeout=5) for _ in range(4)]
    assert [x[0] for x in mp_outcomes].count("ok") == 2
    assert [x for x in mp_outcomes if x[0] == "err"].count(("err", 429)) == 2
    assert r_raw.zcard("style_studio:provider:active_jobs") == 2
    assert r_raw.zcard("style_studio:provider:submit_window") == 2


def test_signing_secret_precedence_and_fail_closed(client, seed_test_data, monkeypatch):
    fake_redis = _InMemoryRedisDouble()
    monkeypatch.setenv("STYLE_STUDIO_ENABLED", "true")
    monkeypatch.setenv("TRYITON_API_KEY", "tryiton_secret_test_key_never_leak")
    slug_a = seed_test_data["salon_a"].slug
    valid_png = _make_valid_png_data_url()

    secret_primary = "primary_style_studio_secret_32_bytes_minimum_001"
    secret_jwt = "jwt_fallback_style_studio_secret_32_bytes_min_002"
    secret_key = "secret_key_fallback_style_studio_32_bytes_min_003"
    short_secret = "too_short_31_bytes_secret_12345"  # 31 bytes

    with patch("app.services.style_studio.security.get_redis_client", return_value=fake_redis):
        # 1. Missing all three secrets -> fails closed with 503 (never falls back to dev secret)
        monkeypatch.delenv("STYLE_STUDIO_SESSION_SECRET", raising=False)
        monkeypatch.delenv("JWT_SECRET", raising=False)
        monkeypatch.delenv("SECRET_KEY", raising=False)
        missing_res = client.post(
            f"/api/v1/public/salons/{slug_a}/style-studio/session",
            json={"consent_accepted": True},
        )
        assert missing_res.status_code == 503
        assert "ruvexi-dev-secret" not in missing_res.text

        # 2. Empty or <32-byte secrets -> fails closed with 503 and never leaks the weak secret
        monkeypatch.setenv("STYLE_STUDIO_SESSION_SECRET", "   ")
        empty_res = client.post(
            f"/api/v1/public/salons/{slug_a}/style-studio/session",
            json={"consent_accepted": True},
        )
        assert empty_res.status_code == 503

        monkeypatch.setenv("STYLE_STUDIO_SESSION_SECRET", short_secret)
        monkeypatch.setenv("JWT_SECRET", secret_jwt)
        short_res = client.post(
            f"/api/v1/public/salons/{slug_a}/style-studio/session",
            json={"consent_accepted": True},
        )
        assert short_res.status_code == 503
        assert short_secret not in short_res.text
        assert secret_jwt not in short_res.text

        # 3. STYLE_STUDIO_SESSION_SECRET takes precedence over JWT_SECRET and SECRET_KEY
        monkeypatch.setenv("STYLE_STUDIO_SESSION_SECRET", secret_primary)
        monkeypatch.setenv("JWT_SECRET", secret_jwt)
        monkeypatch.setenv("SECRET_KEY", secret_key)
        tok_primary = _issue_session(client, slug_a)

        # Removing STYLE_STUDIO_SESSION_SECRET falls back to JWT_SECRET, which must reject tok_primary (403)
        monkeypatch.delenv("STYLE_STUDIO_SESSION_SECRET", raising=False)
        rot_res = client.post(
            f"/api/v1/public/salons/{slug_a}/style-studio/try-on",
            headers={"X-Style-Studio-Session": tok_primary},
            json={"haircut_id": "BobCut", "face_image_base64": valid_png, "consent_accepted": True},
        )
        assert rot_res.status_code == 403
        assert secret_primary not in rot_res.text
        assert secret_jwt not in rot_res.text

        # 4. JWT_SECRET compatibility when STYLE_STUDIO_SESSION_SECRET is unset
        tok_jwt = _issue_session(client, slug_a)
        assert tok_jwt.startswith("stysess_")

        # Removing JWT_SECRET falls back to SECRET_KEY, rejecting tok_jwt (403) and issuing under SECRET_KEY
        monkeypatch.delenv("JWT_SECRET", raising=False)
        jwt_rot = client.post(
            f"/api/v1/public/salons/{slug_a}/style-studio/try-on",
            headers={"X-Style-Studio-Session": tok_jwt},
            json={"haircut_id": "BobCut", "face_image_base64": valid_png, "consent_accepted": True},
        )
        assert jwt_rot.status_code == 403

        tok_secret_key = _issue_session(client, slug_a)
        mock_post_201 = MagicMock(status_code=201, content=b'{"jobId":"prov_secret_ok"}')
        mock_post_201.json.return_value = {"jobId": "prov_secret_ok", "status": "pending"}
        with patch("app.services.style_studio.providers.tryiton_adapter.httpx.AsyncClient") as mock_cls:
            inst = AsyncMock()
            inst.post = AsyncMock(return_value=mock_post_201)
            mock_cls.return_value.__aenter__.return_value = inst
            ok_res = client.post(
                f"/api/v1/public/salons/{slug_a}/style-studio/try-on",
                headers={"X-Style-Studio-Session": tok_secret_key},
                json={"haircut_id": "BobCut", "face_image_base64": valid_png, "consent_accepted": True},
            )
            assert ok_res.status_code == 200


def test_platform_wide_provider_submit_limit_across_salons_and_poll_not_counted(client, seed_test_data, monkeypatch):
    fake_redis = _InMemoryRedisDouble()
    monkeypatch.setenv("STYLE_STUDIO_ENABLED", "true")
    monkeypatch.setenv("STYLE_STUDIO_SESSION_SECRET", "style_studio_test_secret_at_least_32_bytes_long")
    monkeypatch.setenv("TRYITON_API_KEY", "tryiton_secret_test_key_never_leak")
    monkeypatch.setenv("STYLE_STUDIO_PROVIDER_SUBMIT_MAX", "3")
    monkeypatch.setenv("STYLE_STUDIO_PROVIDER_SUBMIT_WINDOW_SECONDS", "60")
    monkeypatch.setenv("STYLE_STUDIO_PROVIDER_MAX_CONCURRENT_JOBS", "10")

    slug_a = seed_test_data["salon_a"].slug
    slug_b = seed_test_data["salon_b"].slug
    valid_png = _make_valid_png_data_url()

    with patch("app.services.style_studio.security.get_redis_client", return_value=fake_redis):
        tok_a = _issue_session(client, slug_a)
        tok_b = _issue_session(client, slug_b)

        mock_post_201 = MagicMock(status_code=201, content=b'{"jobId":"prov_agg_1"}')
        mock_post_201.json.return_value = {"jobId": "prov_agg_1", "status": "pending"}
        mock_get_rl = MagicMock(status_code=429, content=b'{"ok":false,"error":{"name":"RateLimitExceeded"}}')
        mock_get_rl.json.return_value = {"ok": False, "error": {"name": "RateLimitExceeded"}}
        mock_get_ok = MagicMock(status_code=200, content=b'{}')
        mock_get_ok.json.return_value = {"status": "processing"}

        with patch("app.services.style_studio.providers.tryiton_adapter.httpx.AsyncClient") as mock_cls:
            inst = AsyncMock()
            inst.post = AsyncMock(return_value=mock_post_201)
            inst.get = AsyncMock(side_effect=[mock_get_rl, mock_get_ok])
            mock_cls.return_value.__aenter__.return_value = inst

            # 2 submits on Salon A + 1 submit on Salon B = 3 total (matches global limit 3)
            r1 = client.post(
                f"/api/v1/public/salons/{slug_a}/style-studio/try-on",
                headers={"X-Style-Studio-Session": tok_a},
                json={"haircut_id": "BobCut", "face_image_base64": valid_png, "consent_accepted": True},
            )
            r2 = client.post(
                f"/api/v1/public/salons/{slug_a}/style-studio/try-on",
                headers={"X-Style-Studio-Session": tok_a},
                json={"haircut_id": "BobCut", "face_image_base64": valid_png, "consent_accepted": True},
            )
            r3 = client.post(
                f"/api/v1/public/salons/{slug_b}/style-studio/try-on",
                headers={"X-Style-Studio-Session": tok_b},
                json={"haircut_id": "BobCut", "face_image_base64": valid_png, "consent_accepted": True},
            )
            assert r1.status_code == 200
            assert r2.status_code == 200
            assert r3.status_code == 200

            # 4th submit from Salon B blocked by cross-salon platform submit limit -> 429
            r4 = client.post(
                f"/api/v1/public/salons/{slug_b}/style-studio/try-on",
                headers={"X-Style-Studio-Session": tok_b},
                json={"haircut_id": "BobCut", "face_image_base64": valid_png, "consent_accepted": True},
            )
            assert r4.status_code == 429
            assert inst.post.await_count == 3

            # Status polling does not consume submit quota; provider 429 propagates cleanly without leaking secrets
            job_id = r1.json()["job_id"]
            poll_429 = client.get(
                f"/api/v1/public/salons/{slug_a}/style-studio/try-on/{job_id}",
                headers={"X-Style-Studio-Session": tok_a},
            )
            assert poll_429.status_code == 429
            assert "tryiton_secret" not in poll_429.text
            assert inst.post.await_count == 3

            poll_ok = client.get(
                f"/api/v1/public/salons/{slug_a}/style-studio/try-on/{job_id}",
                headers={"X-Style-Studio-Session": tok_a},
            )
            assert poll_ok.status_code == 200
            assert poll_ok.json()["status"] == "processing"


def test_global_concurrency_reservation_release_and_expiry_recovery(client, seed_test_data, monkeypatch):
    fake_redis = _InMemoryRedisDouble()
    monkeypatch.setenv("STYLE_STUDIO_ENABLED", "true")
    monkeypatch.setenv("STYLE_STUDIO_SESSION_SECRET", "style_studio_test_secret_at_least_32_bytes_long")
    monkeypatch.setenv("TRYITON_API_KEY", "tryiton_secret_test_key_never_leak")
    monkeypatch.setenv("STYLE_STUDIO_PROVIDER_SUBMIT_MAX", "20")
    monkeypatch.setenv("STYLE_STUDIO_PROVIDER_MAX_CONCURRENT_JOBS", "2")
    monkeypatch.setenv("STYLE_STUDIO_PROVIDER_CONCURRENCY_TTL_SECONDS", "60")

    slug_a = seed_test_data["salon_a"].slug
    slug_b = seed_test_data["salon_b"].slug
    valid_png = _make_valid_png_data_url()

    with patch("app.services.style_studio.security.get_redis_client", return_value=fake_redis):
        tok_a = _issue_session(client, slug_a)
        tok_b = _issue_session(client, slug_b)

        mock_post_pending = MagicMock(status_code=201, content=b'{"jobId":"prov_c1"}')
        mock_post_pending.json.return_value = {"jobId": "prov_c1", "status": "pending"}
        mock_post_fail = MagicMock(status_code=500, content=b'{"ok":false,"error":{"name":"InternalServerError"}}')
        mock_post_fail.json.return_value = {"ok": False, "error": {"name": "InternalServerError"}}
        mock_get_done = MagicMock(status_code=200, content=b'{}')
        mock_get_done.json.return_value = {"status": "completed", "output": ["https://cdn.tryiton.now/done.png"]}

        with patch("app.services.style_studio.providers.tryiton_adapter.httpx.AsyncClient") as mock_cls:
            inst = AsyncMock()
            inst.post = AsyncMock(side_effect=[mock_post_pending, mock_post_pending, mock_post_fail, mock_post_pending, mock_post_pending])
            inst.get = AsyncMock(return_value=mock_get_done)
            mock_cls.return_value.__aenter__.return_value = inst

            # Fill 2 concurrent slots across Salon A and Salon B
            j1 = client.post(
                f"/api/v1/public/salons/{slug_a}/style-studio/try-on",
                headers={"X-Style-Studio-Session": tok_a},
                json={"haircut_id": "BobCut", "face_image_base64": valid_png, "consent_accepted": True},
            )
            j2 = client.post(
                f"/api/v1/public/salons/{slug_b}/style-studio/try-on",
                headers={"X-Style-Studio-Session": tok_b},
                json={"haircut_id": "BobCut", "face_image_base64": valid_png, "consent_accepted": True},
            )
            assert j1.status_code == 200 and j2.status_code == 200
            assert fake_redis.zcard("style_studio:provider:active_jobs") == 2

            # 3rd concurrent submit blocked -> 429
            blocked = client.post(
                f"/api/v1/public/salons/{slug_b}/style-studio/try-on",
                headers={"X-Style-Studio-Session": tok_b},
                json={"haircut_id": "BobCut", "face_image_base64": valid_png, "consent_accepted": True},
            )
            assert blocked.status_code == 429

            # Poll j1 to completion -> releases 1 reservation
            poll_j1 = client.get(
                f"/api/v1/public/salons/{slug_a}/style-studio/try-on/{j1.json()['job_id']}",
                headers={"X-Style-Studio-Session": tok_a},
            )
            assert poll_j1.status_code == 200
            assert fake_redis.zcard("style_studio:provider:active_jobs") == 1

            # Failed provider submission must immediately release its reservation (still 1 active, not 2)
            failed_sub = client.post(
                f"/api/v1/public/salons/{slug_a}/style-studio/try-on",
                headers={"X-Style-Studio-Session": tok_a},
                json={"haircut_id": "BobCut", "face_image_base64": valid_png, "consent_accepted": True},
            )
            assert failed_sub.status_code == 502
            assert fake_redis.zcard("style_studio:provider:active_jobs") == 1

            # Inject an expired reservation; next submit purges expired entry and succeeds
            fake_redis._zsets["style_studio:provider:active_jobs"]["res_stale_expired"] = int(time.time()) - 30
            tok_a2 = _issue_session(client, slug_a)
            recovered = client.post(
                f"/api/v1/public/salons/{slug_a}/style-studio/try-on",
                headers={"X-Style-Studio-Session": tok_a2},
                json={"haircut_id": "BobCut", "face_image_base64": valid_png, "consent_accepted": True},
            )
            assert recovered.status_code == 200
            assert "res_stale_expired" not in fake_redis._zsets["style_studio:provider:active_jobs"]


def test_concurrent_multi_worker_global_concurrency_guard(client, seed_test_data, monkeypatch):
    fake_redis = _InMemoryRedisDouble()
    monkeypatch.setenv("STYLE_STUDIO_ENABLED", "true")
    monkeypatch.setenv("STYLE_STUDIO_SESSION_SECRET", "style_studio_test_secret_at_least_32_bytes_long")
    monkeypatch.setenv("TRYITON_API_KEY", "tryiton_secret_test_key")
    monkeypatch.setenv("STYLE_STUDIO_PROVIDER_SUBMIT_MAX", "20")
    monkeypatch.setenv("STYLE_STUDIO_PROVIDER_MAX_CONCURRENT_JOBS", "2")

    slug_a = seed_test_data["salon_a"].slug
    slug_b = seed_test_data["salon_b"].slug
    valid_png = _make_valid_png_data_url()

    with patch("app.services.style_studio.security.get_redis_client", return_value=fake_redis):
        tokens = [_issue_session(client, slug_a if i % 2 == 0 else slug_b) for i in range(5)]
        mock_post = MagicMock(status_code=201, content=b'{"jobId":"prov_conc"}')
        mock_post.json.return_value = {"jobId": "prov_conc", "status": "pending"}

        with patch("app.services.style_studio.providers.tryiton_adapter.httpx.AsyncClient") as mock_cls:
            inst = AsyncMock()
            inst.post = AsyncMock(return_value=mock_post)
            mock_cls.return_value.__aenter__.return_value = inst

            def _submit(idx):
                slug = slug_a if idx % 2 == 0 else slug_b
                return client.post(
                    f"/api/v1/public/salons/{slug}/style-studio/try-on",
                    headers={"X-Style-Studio-Session": tokens[idx]},
                    json={"haircut_id": "BobCut", "face_image_base64": valid_png, "consent_accepted": True},
                )

            with ThreadPoolExecutor(max_workers=5) as pool:
                results = list(pool.map(_submit, range(5)))

            codes = [r.status_code for r in results]
            assert codes.count(200) == 2
            assert codes.count(429) == 3


def test_daily_platform_credit_budget_enforced(client, seed_test_data, monkeypatch):
    fake_redis = _InMemoryRedisDouble()
    monkeypatch.setenv("STYLE_STUDIO_ENABLED", "true")
    monkeypatch.setenv("STYLE_STUDIO_SESSION_SECRET", "style_studio_test_secret_at_least_32_bytes_long")
    monkeypatch.setenv("TRYITON_API_KEY", "tryiton_secret_test_key")
    monkeypatch.setenv("STYLE_STUDIO_PLATFORM_DAILY_CREDITS_LIMIT", "2")

    slug_a = seed_test_data["salon_a"].slug
    valid_png = _make_valid_png_data_url()

    with patch("app.services.style_studio.security.get_redis_client", return_value=fake_redis):
        tok_a = _issue_session(client, slug_a)
        mock_post = MagicMock(status_code=201, content=b'{"jobId":"prov_b"}')
        mock_post.json.return_value = {"jobId": "prov_b", "status": "completed"}
        with patch("app.services.style_studio.providers.tryiton_adapter.httpx.AsyncClient") as mock_cls:
            inst = AsyncMock()
            inst.post = AsyncMock(return_value=mock_post)
            mock_cls.return_value.__aenter__.return_value = inst

            for _ in range(2):
                res = client.post(
                    f"/api/v1/public/salons/{slug_a}/style-studio/try-on",
                    headers={"X-Style-Studio-Session": tok_a},
                    json={"haircut_id": "BobCut", "face_image_base64": valid_png, "consent_accepted": True},
                )
                assert res.status_code == 200

            over_budget = client.post(
                f"/api/v1/public/salons/{slug_a}/style-studio/try-on",
                headers={"X-Style-Studio-Session": tok_a},
                json={"haircut_id": "BobCut", "face_image_base64": valid_png, "consent_accepted": True},
            )
            assert over_budget.status_code == 503


def test_outcome_aware_reservation_release_vs_retention(client, seed_test_data, monkeypatch):
    fake_redis = _InMemoryRedisDouble()
    monkeypatch.setenv("STYLE_STUDIO_ENABLED", "true")
    monkeypatch.setenv("STYLE_STUDIO_SESSION_SECRET", "style_studio_test_secret_at_least_32_bytes_long")
    monkeypatch.setenv("TRYITON_API_KEY", "tryiton_secret_test_key")
    monkeypatch.setenv("STYLE_STUDIO_PROVIDER_SUBMIT_MAX", "20")
    monkeypatch.setenv("STYLE_STUDIO_PROVIDER_MAX_CONCURRENT_JOBS", "5")
    monkeypatch.setenv("STYLE_STUDIO_MAX_TRYONS_PER_SESSION", "10")

    slug_a = seed_test_data["salon_a"].slug
    valid_png = _make_valid_png_data_url()

    with patch("app.services.style_studio.security.get_redis_client", return_value=fake_redis):
        tok_a = _issue_session(client, slug_a)

        # 1. Documented HTTP 500 InternalServerError provider rejection -> releases slot (0 active)
        mock_500 = MagicMock(status_code=500, content=b'{"ok":false,"error":{"name":"InternalServerError"}}')
        mock_500.json.return_value = {"ok": False, "error": {"name": "InternalServerError"}}
        with patch("app.services.style_studio.providers.tryiton_adapter.httpx.AsyncClient") as mock_cls:
            inst = AsyncMock()
            inst.post = AsyncMock(return_value=mock_500)
            mock_cls.return_value.__aenter__.return_value = inst
            r500 = client.post(
                f"/api/v1/public/salons/{slug_a}/style-studio/try-on",
                headers={"X-Style-Studio-Session": tok_a},
                json={"haircut_id": "BobCut", "face_image_base64": valid_png, "consent_accepted": True},
            )
            assert r500.status_code == 502
            assert fake_redis.zcard("style_studio:provider:active_jobs") == 0

        # 2. Provider timeout -> ambiguous outcome -> retains slot (1 active)
        with patch("app.services.style_studio.providers.tryiton_adapter.httpx.AsyncClient") as mock_cls:
            inst = AsyncMock()
            inst.post = AsyncMock(side_effect=httpx.TimeoutException("timed out"))
            mock_cls.return_value.__aenter__.return_value = inst
            rto = client.post(
                f"/api/v1/public/salons/{slug_a}/style-studio/try-on",
                headers={"X-Style-Studio-Session": tok_a},
                json={"haircut_id": "BobCut", "face_image_base64": valid_png, "consent_accepted": True},
            )
            assert rto.status_code == 504
            assert "uncertain" in rto.json()["detail"].lower()
            assert fake_redis.zcard("style_studio:provider:active_jobs") == 1

        # 3. Network error -> ambiguous outcome -> retains slot (2 active)
        with patch("app.services.style_studio.providers.tryiton_adapter.httpx.AsyncClient") as mock_cls:
            inst = AsyncMock()
            inst.post = AsyncMock(side_effect=httpx.ConnectError("connection reset"))
            mock_cls.return_value.__aenter__.return_value = inst
            rnet = client.post(
                f"/api/v1/public/salons/{slug_a}/style-studio/try-on",
                headers={"X-Style-Studio-Session": tok_a},
                json={"haircut_id": "BobCut", "face_image_base64": valid_png, "consent_accepted": True},
            )
            assert rnet.status_code == 502
            assert "uncertain" in rnet.json()["detail"].lower()
            assert fake_redis.zcard("style_studio:provider:active_jobs") == 2

        # 4. Malformed JSON / missing jobId -> ambiguous outcome -> retains slot (3 active)
        mock_bad_json = MagicMock(status_code=201, content=b"not-json")
        mock_bad_json.json.side_effect = ValueError("bad json")
        with patch("app.services.style_studio.providers.tryiton_adapter.httpx.AsyncClient") as mock_cls:
            inst = AsyncMock()
            inst.post = AsyncMock(return_value=mock_bad_json)
            mock_cls.return_value.__aenter__.return_value = inst
            rmal = client.post(
                f"/api/v1/public/salons/{slug_a}/style-studio/try-on",
                headers={"X-Style-Studio-Session": tok_a},
                json={"haircut_id": "BobCut", "face_image_base64": valid_png, "consent_accepted": True},
            )
            assert rmal.status_code == 502
            assert fake_redis.zcard("style_studio:provider:active_jobs") == 3

        # 5. Ephemeral job registration failure after provider acceptance -> retains slot (4 active)
        mock_ok = MagicMock(status_code=201, content=b'{"jobId":"prov_ok_reg_fail"}')
        mock_ok.json.return_value = {"jobId": "prov_ok_reg_fail", "status": "pending"}
        with patch("app.services.style_studio.providers.tryiton_adapter.httpx.AsyncClient") as mock_cls, patch(
            "app.services.style_studio.service.register_ephemeral_job",
            side_effect=RuntimeError("redis write failure"),
        ):
            inst = AsyncMock()
            inst.post = AsyncMock(return_value=mock_ok)
            mock_cls.return_value.__aenter__.return_value = inst
            rreg = client.post(
                f"/api/v1/public/salons/{slug_a}/style-studio/try-on",
                headers={"X-Style-Studio-Session": tok_a},
                json={"haircut_id": "BobCut", "face_image_base64": valid_png, "consent_accepted": True},
            )
            assert rreg.status_code == 503
            assert fake_redis.zcard("style_studio:provider:active_jobs") == 4


def test_rolling_window_submit_limit_boundary_behavior(client, seed_test_data, monkeypatch):
    fake_redis = _InMemoryRedisDouble()
    monkeypatch.setenv("STYLE_STUDIO_ENABLED", "true")
    monkeypatch.setenv("STYLE_STUDIO_SESSION_SECRET", "style_studio_test_secret_at_least_32_bytes_long")
    monkeypatch.setenv("TRYITON_API_KEY", "tryiton_secret_test_key")
    monkeypatch.setenv("STYLE_STUDIO_PROVIDER_SUBMIT_MAX", "3")
    monkeypatch.setenv("STYLE_STUDIO_PROVIDER_SUBMIT_WINDOW_SECONDS", "60")
    monkeypatch.setenv("STYLE_STUDIO_PROVIDER_MAX_CONCURRENT_JOBS", "10")
    monkeypatch.setenv("STYLE_STUDIO_MAX_TRYONS_PER_SESSION", "10")

    slug_a = seed_test_data["salon_a"].slug
    slug_b = seed_test_data["salon_b"].slug
    valid_png = _make_valid_png_data_url()

    # Use a real base clock >= current epoch so signed session exp_ts stays valid
    base_ts = time.time()
    clock = {"now": base_ts}
    monkeypatch.setattr("app.services.style_studio.security.time.time", lambda: clock["now"])

    with patch("app.services.style_studio.security.get_redis_client", return_value=fake_redis):
        tok_a = _issue_session(client, slug_a)
        tok_b = _issue_session(client, slug_b)
        mock_post = MagicMock(status_code=201, content=b'{"jobId":"prov_rw"}')
        mock_post.json.return_value = {"jobId": "prov_rw", "status": "completed"}

        with patch("app.services.style_studio.providers.tryiton_adapter.httpx.AsyncClient") as mock_cls:
            inst = AsyncMock()
            inst.post = AsyncMock(return_value=mock_post)
            mock_cls.return_value.__aenter__.return_value = inst

            # t = +0s: 2 submits (Salon A)
            for _ in range(2):
                assert client.post(
                    f"/api/v1/public/salons/{slug_a}/style-studio/try-on",
                    headers={"X-Style-Studio-Session": tok_a},
                    json={"haircut_id": "BobCut", "face_image_base64": valid_png, "consent_accepted": True},
                ).status_code == 200

            # t = +50s: 1 submit (Salon B) -> 3/3 used
            clock["now"] = base_ts + 50.0
            assert client.post(
                f"/api/v1/public/salons/{slug_b}/style-studio/try-on",
                headers={"X-Style-Studio-Session": tok_b},
                json={"haircut_id": "BobCut", "face_image_base64": valid_png, "consent_accepted": True},
            ).status_code == 200

            # t = +55s: 4th submit rejected (429)
            clock["now"] = base_ts + 55.0
            assert client.post(
                f"/api/v1/public/salons/{slug_b}/style-studio/try-on",
                headers={"X-Style-Studio-Session": tok_b},
                json={"haircut_id": "BobCut", "face_image_base64": valid_png, "consent_accepted": True},
            ).status_code == 429

            # t = +61s: the 2 submits from t=+0s leave the 60s rolling window, while t=+50s remains active (1/3 used)
            # So exactly 2 more submits succeed, and the 3rd is rejected (proving true rolling window, not fixed reset)
            clock["now"] = base_ts + 61.0
            for _ in range(2):
                assert client.post(
                    f"/api/v1/public/salons/{slug_a}/style-studio/try-on",
                    headers={"X-Style-Studio-Session": tok_a},
                    json={"haircut_id": "BobCut", "face_image_base64": valid_png, "consent_accepted": True},
                ).status_code == 200

            assert client.post(
                f"/api/v1/public/salons/{slug_b}/style-studio/try-on",
                headers={"X-Style-Studio-Session": tok_b},
                json={"haircut_id": "BobCut", "face_image_base64": valid_png, "consent_accepted": True},
            ).status_code == 429


def test_http_5xx_and_unrecognized_errors_classified_conservatively(client, seed_test_data, monkeypatch):
    fake_redis = _InMemoryRedisDouble()
    monkeypatch.setenv("STYLE_STUDIO_ENABLED", "true")
    monkeypatch.setenv("STYLE_STUDIO_SESSION_SECRET", "style_studio_test_secret_at_least_32_bytes_long")
    monkeypatch.setenv("TRYITON_API_KEY", "tryiton_secret_test_key_never_leak")
    monkeypatch.setenv("STYLE_STUDIO_PROVIDER_SUBMIT_MAX", "20")
    monkeypatch.setenv("STYLE_STUDIO_PROVIDER_MAX_CONCURRENT_JOBS", "10")
    monkeypatch.setenv("STYLE_STUDIO_MAX_TRYONS_PER_SESSION", "10")

    slug_a = seed_test_data["salon_a"].slug
    valid_png = _make_valid_png_data_url()

    with patch("app.services.style_studio.security.get_redis_client", return_value=fake_redis):
        tok_a = _issue_session(client, slug_a)

        # Documented HTTP 500 InternalServerError -> definitive rejection, releases slot
        doc_500 = MagicMock(status_code=500, content=b'{"ok":false,"error":{"name":"InternalServerError"}}')
        doc_500.json.return_value = {"ok": False, "error": {"name": "InternalServerError"}}
        with patch("app.services.style_studio.providers.tryiton_adapter.httpx.AsyncClient") as mock_cls:
            inst = AsyncMock()
            inst.post = AsyncMock(return_value=doc_500)
            mock_cls.return_value.__aenter__.return_value = inst
            res = client.post(
                f"/api/v1/public/salons/{slug_a}/style-studio/try-on",
                headers={"X-Style-Studio-Session": tok_a},
                json={"haircut_id": "BobCut", "face_image_base64": valid_png, "consent_accepted": True},
            )
            assert res.status_code == 502
            assert "tryiton_secret" not in res.text
            assert fake_redis.zcard("style_studio:provider:active_jobs") == 0

        # Generic 500 (missing InternalServerError), 502, 503, 504, and unknown 520 -> ambiguous, retain slots
        for idx, (code, body) in enumerate(
            [
                (500, b'{"error":"unrecognized"}'),
                (502, b"Bad Gateway"),
                (503, b"Service Unavailable"),
                (504, b"Gateway Timeout"),
                (520, b"Unknown Origin Error"),
            ],
            start=1,
        ):
            mock_ambig = MagicMock(status_code=code, content=body)
            mock_ambig.json.side_effect = ValueError("non-json")
            with patch("app.services.style_studio.providers.tryiton_adapter.httpx.AsyncClient") as mock_cls:
                inst = AsyncMock()
                inst.post = AsyncMock(return_value=mock_ambig)
                mock_cls.return_value.__aenter__.return_value = inst
                res = client.post(
                    f"/api/v1/public/salons/{slug_a}/style-studio/try-on",
                    headers={"X-Style-Studio-Session": tok_a},
                    json={"haircut_id": "BobCut", "face_image_base64": valid_png, "consent_accepted": True},
                )
                assert res.status_code == (502 if code == 500 else code)
                assert "uncertain" in res.json()["detail"].lower()
                assert "tryiton_secret" not in res.text
                assert fake_redis.zcard("style_studio:provider:active_jobs") == idx
