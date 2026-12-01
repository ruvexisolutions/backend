# RUVEXI AI Style Studio — Architecture, Privacy & Cost Guardrails

## 1. Overview & Data Flow
AI Style Studio is a customer-facing module embedded in the public salon booking flow (`/book` and `/{salonSlug}/book`). It allows adult customers (18+) to:
1. Review privacy/retention terms and provide explicit consent.
2. Perform **on-device** facial landmark & lighting analysis via pinned `@mediapipe/tasks-vision@1.2.3` (`FaceLandmarker`) in `website/src/lib/face-landmarker.ts` without uploading photos to RUVEXI servers. If MediaPipe fails to load, the UI fails closed (no synthetic oval or fabricated ratios) and allows manual face-shape selection.
3. Submit optional inclusive preferences (`preferred_length`, `preferred_style`, `maintenance`, `hair_color`) to `POST /api/v1/public/salons/{salon_slug}/style-studio/recommendations`.
4. Obtain a server-issued, HMAC-signed, salon-bound anonymous session (`POST /style-studio/session`), then optionally request an external virtual hairstyle try-on (`POST /try-on` + `GET /try-on/{job_id}`) via `TryItOnAdapter`.
5. Select a style (with or without generating a preview) and optionally share only the approved textual preference (`[AI Style Studio Preference] Style: ...`) in booking notes.

## 2. Backend Endpoints & Trust Boundaries
Router: `backend/app/api/v1/style_studio_router.py` (registered in `backend/app/main.py`):
- `GET /api/v1/public/salons/{salon_slug}/style-studio/catalog`
- `POST /api/v1/public/salons/{salon_slug}/style-studio/session` (`Cache-Control: no-store`)
- `POST /api/v1/public/salons/{salon_slug}/style-studio/recommendations`
- `POST /api/v1/public/salons/{salon_slug}/style-studio/try-on` (`Cache-Control: no-store`)
- `GET /api/v1/public/salons/{salon_slug}/style-studio/try-on/{job_id}` (`Cache-Control: no-store`)

Security & session guarantees:
- **Entitled salons only:** Enforces PRR-02A/02B salon entitlement (`403` suspended, `402` expired trial/subscription).
- **Fail-closed:** Returns `503` when `STYLE_STUDIO_ENABLED=false` (default), `TRYITON_API_KEY` is missing, or Redis is unavailable.
- **Server-issued session identity:** HMAC-SHA256 signed `stysess_*` tokens bound to `salon_id` with 1-hour expiration. Signing secret resolves strictly from `STYLE_STUDIO_SESSION_SECRET` → `JWT_SECRET` → `SECRET_KEY` (minimum 32 bytes, failing closed with `503` if absent or too short — no dev fallback). Arbitrary client-generated IDs and cross-salon tokens are rejected (`401`/`403`).
- **Trusted-proxy rate limiting:** Extracts client IP using `STYLE_STUDIO_TRUSTED_PROXIES` / `TRUST_RAILWAY_PROXY` (never blindly trusts spoofed leftmost `X-Forwarded-For`), enforced via distributed Redis counters.
- **Provider result URL validation:** Only `https://` URLs on approved TryItOn CDN hosts (`cdn.tryiton.now`, `tryiton.now`) are returned to the client.

## 3. Provider Cost Guardrails
All try-on quotas are enforced atomically in Redis (`_ATOMIC_QUOTA_LUA` in `security.py`):
- **Per-session cap:** `STYLE_STUDIO_MAX_TRYONS_PER_SESSION=3`
- **Per-salon window cap:** `STYLE_STUDIO_SALON_TRYON_MAX=20` per `STYLE_STUDIO_RATE_LIMIT_WINDOW_SECONDS=60`
- **Platform-wide provider submission limit (cross-salon):** `STYLE_STUDIO_PROVIDER_SUBMIT_MAX=8` per `STYLE_STUDIO_PROVIDER_SUBMIT_WINDOW_SECONDS=60`, enforced via an **atomic Redis sorted-set (`ZSET`) rolling window** (`style_studio:provider:submit_window` using millisecond timestamps; leaves headroom below TryItOn's documented 10-submissions/minute account limit; status polls are never counted as submissions)
- **Global concurrent-job guard (outcome-aware):** `STYLE_STUDIO_PROVIDER_MAX_CONCURRENT_JOBS=3` backed by a Redis ZSET (`style_studio:provider:active_jobs`) with `STYLE_STUDIO_PROVIDER_CONCURRENCY_TTL_SECONDS=360` auto-expiry recovery. Reservations are released idempotently on genuine terminal job completion/failure (`completed`/`failed`) or **definitive** provider rejections (e.g. HTTP `400`/`401`/`402`/`403`/`422`/`429`/confirmed `500`). **Ambiguous** submission outcomes (provider timeout, network interruption, gateway `504`, malformed JSON, missing `jobId`, or job registration failure after provider acceptance) **retain** the reservation until TTL expiry and return an uncertain-status error without auto-resubmitting.
- **Platform daily credit ceiling:** `STYLE_STUDIO_PLATFORM_DAILY_CREDITS_LIMIT=500` (fails closed with `503` when reached)
- **Alert threshold:** `STYLE_STUDIO_PLATFORM_ALERT_CREDITS_THRESHOLD=400` (logs warning without PII)
- **TryItOn error mapping:** `429 OutOfCredits` → `503`; `RateLimitExceeded` / `ConcurrencyLimitExceeded` → `429`; timeout → `504`; `400`/`422` → `400`.
- **Centralized cost confirmation, existing-job recovery & monotonic polling deadline:**
  - All frontend generation paths (`Recommendations → Preview`, `Prev`/`Next`, `Compare / Try Another`, `Back`) route through one centralized submission handler (`requestTryOnGeneration`). After the first generation in a session, **every** subsequent generation requires explicit customer confirmation disclosing that a new job may consume another provider credit.
  - Polling enforces a **real monotonic 270-second elapsed-time deadline** (`Date.now()`), including request duration and bounded `429` exponential backoff (`2s → 4s → 8s → 16s`, up to 3 consecutive `429`s).
  - Transient polling failures (`429` exhaustion, network errors, `5xx`/`504`/`503`) enter a recoverable `poll_error` state that preserves `activeJobId` and offers **Check Existing Job Status** (polling the existing job without calling `submit` or consuming credits) alongside booking continuation.

*Note: Monetary price per credit must be confirmed directly against the live TryItOn account pricing before setting production financial caps.*

## 4. Privacy & Retention Disclosure (TryItOn)
- **Adult-only (18+):** No photographs of children are permitted.
- **On-device analysis:** Facial proportions are computed locally; photos are never uploaded just for face shape.
- **Transfer & onward processing:** Only when virtual try-on is requested is the photo sent to RUVEXI's server and forwarded to TryItOn and its underlying AI model provider.
- **Retention:** TryItOn holds input photos temporarily in its processing queue and removes them upon completion. Generated preview images remain on `cdn.tryiton.now` for approximately **72 hours**, while job metadata (IDs, status, timestamps) is retained under TryItOn's account terms. RUVEXI does not store selfies or generated images in PostgreSQL or permanent file storage.

## 5. Staging Provider-Account Isolation
A separate API key under the same TryItOn account shares credits and rate limits with production. Staging validation must therefore use a **separately isolated staging TryItOn account**:
- `STYLE_STUDIO_ENABLED=true` (staging only; keep production `STYLE_STUDIO_ENABLED=false`)
- `STYLE_STUDIO_SESSION_SECRET` (32+ bytes, independent of production secrets)
- `TRYITON_API_KEY` (dedicated staging TryItOn account credential, never committed or logged)
- `TRYITON_BASE_URL=https://tryiton.now/api/v1`
- `STYLE_STUDIO_REDIS_URL` (isolated staging Redis)
- `STYLE_STUDIO_PROVIDER_SUBMIT_MAX=8`, `STYLE_STUDIO_PROVIDER_SUBMIT_WINDOW_SECONDS=60`, `STYLE_STUDIO_PROVIDER_MAX_CONCURRENT_JOBS=3`
- `STYLE_STUDIO_PLATFORM_DAILY_CREDITS_LIMIT` (conservative staging cap, e.g. `10`)
- Keep `AI_ENABLED=false` and Meta WhatsApp integrations disabled.

## 6. Controlled One-Job Staging Validation Procedure
Before enabling broader staging usage, run **one** explicitly authorized validation job using:
- Dedicated staging TryItOn account + staging Redis + no customer/production data
- Synthetic or test-only adult portrait + explicit consent
- A single supported hairstyle (`num_samples=1`, max `1` credit intended cost)

Record all 9 verification items:
1. Provider submission response and HTTP status.
2. Internal RUVEXI job ID (`styjob_*`).
3. Provider job ID (stored server-side in Redis only; never exposed to customers).
4. Polling timestamps and status transitions.
5. Final result URL host validation (`cdn.tryiton.now` / `tryiton.now` HTTPS only).
6. Image display success in the comparison UI.
7. Confirmed credit usage (`1` credit) from the staging provider account dashboard.
8. Safe error handling (no raw credentials, base64 payloads, or private URLs exposed).
9. Confirmation that submitted/generated images are absent from RUVEXI PostgreSQL and permanent storage.

## 7. Pre-Activation Checklist
1. Complete TryItOn DPA, subprocessor, and data-transfer review.
2. Confirm TryItOn commercial pricing per credit and set `STYLE_STUDIO_PLATFORM_DAILY_CREDITS_LIMIT`.
3. Provision Redis (`REDIS_URL` / `STYLE_STUDIO_REDIS_URL`) and server-only `TRYITON_API_KEY`.
4. Set `STYLE_STUDIO_ENABLED=true` only after final review.
