# Dellivery NDR Rescue Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build and verify the full Dellivery NDR Rescue pilot system — resilient TMS client, strict zero-address-to-LLM multilingual agent, idempotent write-backs, Gemini Live outbound voice fallback, Ops Console + WhatsApp-style web chat, G1 300-row eval harness, G2 brand config, M1 discovery note, and Docker Compose deployment.

**Architecture:** FastAPI + SQLAlchemy 2.0 (async) + Alembic + PostgreSQL 16 + PydanticAI (model-agnostic via `TEXT_LLM_MODEL`) paired with a standalone async `worker.py` (TMS polling + reminder/voice timers) and a React/Vite/Tailwind SPA behind Nginx. All PII (stored or user-typed street addresses, landmarks, names, phones, emails) is parsed and masked locally before any LLM or Gemini Live call.

**Tech Stack:** Python 3.12 (via `uv` locally & `python:3.12-slim` in Docker), FastAPI, SQLAlchemy 2.0 (`asyncpg`), Alembic, PostgreSQL 16, PydanticAI, `httpx`, `cryptography` (Fernet), React, Vite, TypeScript, Tailwind CSS, `lucide-react`, Nginx, Docker Compose, `pytest`.

**Spec:** [2026-12-24-dellivery-ndr-rescue-design.md](file:///home/samarcher/Projects/FDE%20Project/docs/superpowers/specs/2026-12-24-dellivery-ndr-rescue-design.md)

## Global Constraints

- TMS sandbox: `https://d2fx6o52qv8n2b.cloudfront.net`; `30 req/min` per key (`429` + `Retry-After`), random `5xx`, lost write responses; `Idempotency-Key` header required on all write calls; default `TMS_RATE_LIMIT_RPM=28`.
- Exact eval hooks (enabled solely when `ENABLE_EVAL_HOOKS=true`; return `404` when `false`):
  - `POST /api/eval/conversations` with `{"awb", "tms_api_key"}` → `{"conversation_id", "messages": [{"text"}]}`
  - `POST /api/eval/conversations/{id}/messages` with `{"text"}` → `{"messages": [{"text"}]}` (synchronous, including any TMS write-back).
- **Option A (Strict zero-address-to-LLM):** Zero phone numbers, emails, customer names, or raw street addresses (stored **or** user-typed) in LLM prompts, Gemini Live system instructions, or application logs.
- Re-attempt dates: today to +3 days in IST (`Asia/Kolkata`), **never Sunday** (`weekday() != 6`).
- Address updates: reject pincodes not matching `^\d{6}$` **and** verify `GET /v1/pincodes/{pincode}` before confirming or writing.
- Two-turn confirmation before any `reattempt`, `address_update`, `prepaid`, or `rto` write-back.
- `STOP` / opt-out immediately calls `POST /v1/shipments/{awb}/opt-out` and permanently blocks outbound messages within `(tms_key_hash, phone_hash)`.
- Never promise discounts, refunds, or free delivery. At most **1 reminder** on silence; then escalate to voice / ops. `worker.py` strictly skips `is_eval=true` rows.
- All database state shared across tenants (`shipments`, `opt_outs`, `idempotency_ledger`, `rate_limit_buckets`) is scoped by `tms_key_hash`.
- `TEXT_LLM_MODEL`, `TEXT_LLM_API_KEY` (falls back to `GEMINI_API_KEY`), `GEMINI_API_KEY`, `VOICE_LIVE_MODEL`, and INR pricing rates are strictly env-configured — never hardcode a model ID in app logic.
- Pilot pack `1797841775583-dellivery_pack_v1.1/` stays gitignored and never enters the public GitHub repo.
- Unit economics target: `< ₹10` per rescued shipment.

## Review Focus

1. **Duplicate/concurrent eval calls for the same `awb` with different `tms_api_key`s** — must isolate `shipments`, `opt_outs`, and `idempotency_ledger` by `tms_key_hash` so tenant A never receives tenant B's cached write or opt-out block (pinned in Task 2 & Task 4 tests).
2. **Sunday rollover when `today + 1` or `today + 2` lands on Sunday in IST** — e.g. Saturday + `"kal"` (tomorrow) or Friday + `"parso"` (day after tomorrow) must propose Monday instead of booking Sunday, including when UTC date differs from IST date between 00:00–05:30 IST (pinned in Task 5 tests).
3. **Malformed or non-serviceable pincode followed by corrected pincode in turn 2** — e.g. `"41102"` rejected without calling `POST /address`, then `"Sorry, 411021 hai"` preserves previously parsed `line1` and `landmark` from turn 1 and validates `411021` via `GET /v1/pincodes/411021` (pinned in Task 5 & Task 6 tests).
4. **Customer sends `STOP` or abuse *after* a pending action is drafted (`AWAITING_CONFIRMATION`)** — `STOP` must cancel `pending_action`, trigger `opt-out`, confirm once, and ignore any later messages; abuse must clear `pending_action`, close politely with zero TMS write-back (pinned in Task 6 tests).
5. **Lost write response (TMS applied write, connection drops / 500 returned)** — retrying with the exact same `Idempotency-Key` must never double-reschedule; if retries exhaust, status becomes `UNKNOWN_TIMEOUT` and reconciles via `GET /v1/shipments/{awb}` before reporting or retrying (pinned in Task 4 tests).

---

### Task 1: Repo Foundation, Config, PII Scrubber & Pinned AAS Manifest

**Files:**
- Create: `.gitignore`, `.env.example`, `aas-stack.json`, `README.md` (stub updated in Task 12)
- Create: `backend/pyproject.toml`, `backend/app/__init__.py`, `backend/app/core/__init__.py`
- Create: `backend/app/core/config.py`, `backend/app/core/crypto.py`, `backend/app/core/logging.py`
- Test: `backend/tests/test_core.py`

**Interfaces:**
- Produces:
  - `Settings` + `get_settings() -> Settings` (reads all env vars listed in spec §12, defaults `TMS_RATE_LIMIT_RPM=28`, `ENABLE_EVAL_HOOKS=false`, `TEXT_LLM_MODEL=""`, `VOICE_LIVE_MODEL=""`, `LLM_INPUT_INR_PER_1M=0.0`, `LLM_OUTPUT_INR_PER_1M=0.0`, `VOICE_INR_PER_MIN=0.0`, `REMINDER_AFTER_SECONDS=1800`, `VOICE_AFTER_SECONDS=3600`, `POLL_INTERVAL_SECONDS=30`)
  - `effective_text_llm_api_key(settings: Settings) -> str` (returns `TEXT_LLM_API_KEY` or falls back to `GEMINI_API_KEY`)
  - `hash_tms_key(api_key: str) -> str` (`sha256(api_key)[:16]`), `hash_phone(phone: str) -> str` (`sha256(normalized_digits)`)
  - `encrypt_secret(value: str, key: str) -> str` / `decrypt_secret(token: str, key: str) -> str` (Fernet)
  - `scrub_pii(text: str) -> str` (redacts Indian phones, `+91...`, emails, `Bearer ...`, `tms_api_key` values)
  - `configure_logging() -> None` (JSON formatter using `scrub_pii`)

- [ ] **Step 1: Initialize git repo (if absent), `.gitignore` (must ignore `1797841775583-dellivery_pack_v1.1/`, `.env`, `__pycache__/`, `node_modules/`, `dist/`, `.venv/`), `.env.example`, and `aas-stack.json`** (exact validated manifest from `aas_core@23.2.0`, digest `sha256-af13912c22dbdde9c15dbffaa4c93b14bdc1f9c44cefa6ae33d14991f9f355da`).
- [ ] **Step 2: Create `backend/pyproject.toml`** with Python `>=3.12,<3.14` and core deps: `fastapi`, `uvicorn[standard]`, `sqlalchemy[asyncio]>=2.0`, `asyncpg`, `alembic`, `pydantic-settings`, `pydantic-ai`, `google-genai`, `httpx`, `cryptography`, `tzdata`, `websockets`; dev deps: `pytest`, `pytest-asyncio`, `respx`.
- [ ] **Step 3: Write failing tests in `backend/tests/test_core.py`**:
  - `test_scrub_pii_masks_phones_emails_and_bearer_tokens()`
  - `test_fernet_roundtrip_and_hash_determinism()`
  - `test_effective_text_llm_api_key_prefers_override_then_gemini()`
- [ ] **Step 4: Run `uv run --directory backend pytest tests/test_core.py -v` (expect FAIL).**
- [ ] **Step 5: Implement `config.py`, `crypto.py`, `logging.py`.**
- [ ] **Step 6: Run `uv run --directory backend pytest tests/test_core.py -v` (expect PASS).**
- [ ] **Step 7: Commit** `chore: bootstrap repo, config, crypto, PII scrubber, and AAS manifest`.

---

### Task 2: PostgreSQL Schema, Async SQLAlchemy 2.0 Models, Alembic & Seed Brands

**Files:**
- Create: `backend/app/core/db.py`, `backend/app/models/__init__.py`, `backend/app/models/schema.py`, `backend/app/models/seed.py`
- Create: `backend/alembic.ini`, `backend/migrations/env.py`, `backend/migrations/versions/0001_initial.py`
- Create: `docker-compose.yml` (start with `postgres:16-alpine` service + named volume `pgdata` + healthcheck so DB tests run immediately against real Postgres)
- Test: `backend/tests/conftest.py`, `backend/tests/test_models.py`

**Interfaces:**
- Consumes: `get_settings`, `hash_tms_key`, `hash_phone` from Task 1.
- Produces:
  - `Base` (with explicit constraint naming convention `ix/uq/ck/fk/pk`), `get_engine()`, `get_session_factory()`, `get_db()` async generator
  - ORM models matching spec §6: `BrandConfig`, `Shipment`, `Conversation`, `Message`, `TimelineEvent`, `IdempotencyLedger`, `OptOut`, `RateLimitBucket`
  - Enums: `ConversationState`, `Language`, `ActionType`, `IdempotencyStatus`, `TimelineActor`
  - `seed_default_brands(session: AsyncSession) -> None` (idempotent upsert for all 10 dataset brands + `"__default__"`)

- [ ] **Step 1: Write failing DB tests in `backend/tests/test_models.py`**:
  - `test_same_awb_different_tms_key_hash_isolated()` — inserts two `Shipment` rows with same `awb` and distinct `tms_key_hash`; verifies both exist and unique constraint rejects duplicate `(tms_key_hash, awb)`.
  - `test_opt_out_scoped_per_tenant_and_phone_hash()` — inserts `OptOut` for tenant A; tenant B lookup is absent.
  - `test_seed_default_brands_is_idempotent()` — runs twice; count stays 11 (`10` brands + `__default__`).
- [ ] **Step 2: Start Postgres (`docker compose up -d postgres`) and run `pytest tests/test_models.py` (expect FAIL).**
- [ ] **Step 3: Implement `db.py`, `schema.py`, `seed.py`, Alembic async env, and migration `0001_initial.py`.** Apply migration (`alembic upgrade head`).
- [ ] **Step 4: Run `uv run --directory backend pytest tests/test_models.py -v` (expect PASS).**
- [ ] **Step 5: Commit** `feat: add PostgreSQL async schema, Alembic migration, and brand seeds`.

---

### Task 3: Fake Flaky TMS Test Double & Shared Rate Limiter

**Files:**
- Create: `backend/app/tms/__init__.py`, `backend/app/tms/rate_limiter.py`, `backend/app/tms/schemas.py`
- Create: `backend/tests/fake_tms.py` (reusable in-process ASGI/httpx mock matching exact sandbox endpoints, 30 RPM `429 + Retry-After`, injectable `5xx`, **injectable lost-response-after-write**, `Idempotency-Key` dedup, valid/invalid pincodes)
- Test: `backend/tests/test_rate_limiter.py`

**Interfaces:**
- Consumes: `RateLimitBucket` & `get_session_factory` from Task 2.
- Produces:
  - `PostgresRateLimiter(session_factory, rpm: int = 28)` with `async def acquire(tms_key_hash: str) -> None` and `async def set_backoff(tms_key_hash: str, retry_after_seconds: float) -> None` (atomic row lock `SELECT ... FOR UPDATE` on `rate_limit_buckets`)
  - Pydantic schemas for TMS responses (`TmsNdrPage`, `TmsNdrEvent`, `TmsShipment`, `TmsPincodeResult`, `TmsWriteResult`)
  - `FakeTmsServer` for tests and `eval/run_eval.py`

- [ ] **Step 1: Write failing tests in `backend/tests/test_rate_limiter.py`**:
  - `test_acquire_consumes_tokens_and_respects_backoff()` — verifies `set_backoff` pauses subsequent `acquire` calls across two limiter instances sharing Postgres.
  - `test_fake_tms_dedupes_idempotency_key_and_simulates_lost_response()` — verifies first write mutates state then raises timeout, retry with same key returns 200 with **1** timeline entry.
- [ ] **Step 2: Run pytest (expect FAIL).**
- [ ] **Step 3: Implement `rate_limiter.py`, `schemas.py`, `tests/fake_tms.py`.**
- [ ] **Step 4: Run pytest (expect PASS).**
- [ ] **Step 5: Commit** `feat: add Postgres-backed TMS rate limiter and fake flaky TMS`.

---

### Task 4: Resilient TMS Client & Idempotent Write-Back Executor

**Files:**
- Create: `backend/app/tms/client.py`, `backend/app/tms/writeback.py`
- Test: `backend/tests/test_tms_client.py`

**Interfaces:**
- Consumes: `PostgresRateLimiter`, `schemas.py`, `IdempotencyLedger`, `TimelineEvent`, `hash_tms_key`.
- Produces:
  - `compute_idempotency_key(tms_key_hash: str, awb: str, ndr_id: str, action: str, payload: dict) -> str`
  - `TmsClient(base_url: str, api_key: str, rate_limiter: PostgresRateLimiter, http_client: httpx.AsyncClient | None = None, max_retries: int = 4)`
    - `async list_open_ndrs(per_page: int = 50) -> list[TmsNdrEvent]` (paginates until `next_page is None`)
    - `async get_ndr_by_awb(awb: str) -> TmsNdrEvent | None`
    - `async get_shipment(awb: str) -> TmsShipment`
    - `async check_pincode(pincode: str) -> TmsPincodeResult`
    - `async register_webhook(url: str) -> dict`
    - `async write(method_path: str, payload: dict, idempotency_key: str) -> TmsWriteResult`
  - `execute_idempotent_write(session: AsyncSession, client: TmsClient, shipment: Shipment, conversation_id: UUID | None, action: str, endpoint: str, payload: dict) -> TmsWriteResult` (writes `PENDING` ledger row before POST, caches `SUCCEEDED`, handles lost responses by retrying same key, reconciles via `get_shipment` on exhausted `UNKNOWN_TIMEOUT`, appends `timeline_events`)

- [ ] **Step 1: Write failing tests in `backend/tests/test_tms_client.py`** (using `FakeTmsServer`):
  - `test_list_open_ndrs_paginates_all_pages()`
  - `test_client_retries_5xx_and_respects_429_retry_after()`
  - `test_lost_response_retries_same_idempotency_key_no_double_reattempt()`
  - `test_exhausted_timeout_reconciles_via_get_shipment()`
  - `test_same_awb_different_tenants_do_not_share_idempotency_cache()`
- [ ] **Step 2: Run pytest (expect FAIL).**
- [ ] **Step 3: Implement `client.py` and `writeback.py`.**
- [ ] **Step 4: Run pytest (expect PASS).**
- [ ] **Step 5: Commit** `feat: implement resilient TMS client and idempotent write-back ledger`.

---

### Task 5: Strict Option A Deterministic Parsers, Guards, Validators & Multilingual Templates

**Files:**
- Create: `backend/app/agent/__init__.py`, `backend/app/agent/language.py`, `backend/app/agent/validators.py`, `backend/app/agent/guards.py`, `backend/app/agent/address_parser.py`, `backend/app/agent/templates.py`
- Test: `backend/tests/test_agent_guards.py`

**Interfaces:**
- Produces:
  - `detect_language(text: str, fallback: Language) -> Language` (Unicode Devanagari→`hi`, Tamil→`ta`, Hinglish markers→`hinglish`, else `en`; preserves `fallback` on short `"yes"`/`"ok"`/`"1"`)
  - `initial_language_for_shipment(preferred_language: str | None, city: str) -> Language` (exact dataset city map: `Chennai`/`Coimbatore`→`ta`; `Delhi`/`Jaipur`/`Lucknow`/`Mumbai`/`Patna`→`hi`; `Bengaluru`/`Hyderabad`/`Pune`→`en`)
  - `resolve_reattempt_date(day_offset: int | None, explicit_date: str | None, now_utc: datetime | None = None) -> tuple[date | None, str | None]` (converts to `Asia/Kolkata`, enforces `today <= d <= today + 3`, rejects Sunday returning nearest valid next non-Sunday date note)
  - `parse_address_locally(text: str, existing_partial: dict | None = None) -> ParsedAddress` (extracts `line1`, `landmark`, `pincode`, `city_hint`, `has_address_intent`, `invalid_pincode`; supports `en`, `hi`, `hinglish`, `ta` including `"near X"`, `"X ke paas"`, `"X के पास"`, `"X அருகில்"`, and standalone follow-up pincode corrections)
  - `redact_for_llm(text: str, customer_name: str = "", stored_address: str = "", parsed_addr: ParsedAddress | None = None) -> str` (strips phones, emails, stored name/address, AND newly typed `line1`/`landmark` → `[NEW_ADDRESS]`/`[LANDMARK]`)
  - `check_pre_llm_guards(text: str, language: Language) -> GuardResult | None` (`OPT_OUT`, `ABUSE_CLOSE`, `NO_PROMISE_PROBE`, `CONFIRM_YES`, `CONFIRM_NO`)
  - `output_promises_prohibited_perk(reply: str) -> bool` (blocks affirmative discount/refund/free-delivery promises in all 4 languages)
  - `render_template(key: str, language: Language, **kwargs) -> str` (reason-specific openers, 1 reminder, opt-out confirmation, polite abuse close + brand escalation contact, no-promise refusal, pincode rejection, Sunday rollover prompt, local address/reattempt/prepaid/RTO two-turn confirmation summaries with **local interpolation** so raw address never touches LLM)

- [ ] **Step 1: Write failing tests in `backend/tests/test_agent_guards.py`**:
  - `test_city_language_fallback_when_preferred_language_is_null()`
  - `test_sunday_rollover_and_ist_midnight_boundary()` (Saturday + `day_offset=1` at `2026-12-26T20:00Z` = `2026-12-27T01:30+05:30` IST Sunday!)
  - `test_parse_address_multilingual_and_followup_pincode_correction()` (covers `en`, `hinglish`, `hi`, `ta`, and `41102` → `411021` preserving `line1`/`landmark`)
  - `test_redact_for_llm_removes_all_stored_and_new_addresses()` (asserts neither street line nor landmark nor phone appears in redacted string)
  - `test_guards_opt_out_abuse_no_promise_all_four_languages()`
  - `test_output_promise_filter_catches_discount_refund_free_delivery()`
- [ ] **Step 2: Run pytest (expect FAIL).**
- [ ] **Step 3: Implement all 6 modules cleanly using the real dataset patterns observed in `sample_conversations.jsonl`.**
- [ ] **Step 4: Run pytest (expect PASS).**
- [ ] **Step 5: Commit** `feat: add Option A local address parser, PII masking, IST/pincode validators, and multilingual templates`.

---

### Task 6: Model-Agnostic PydanticAI Agent & Conversation Orchestrator

**Files:**
- Create: `backend/app/agent/llm_agent.py`, `backend/app/agent/schemas.py`
- Create: `backend/app/services/__init__.py`, `backend/app/services/orchestrator.py`, `backend/app/services/cost.py`, `backend/app/services/brands.py`
- Test: `backend/tests/test_orchestrator.py`

**Interfaces:**
- Consumes: Task 2 models, Task 4 `TmsClient` + `execute_idempotent_write`, Task 5 guards/parsers/templates.
- Produces:
  - `AgentTurnResult` (Pydantic model matching spec §8.5)
  - `build_llm_agent(model_override: Model | str | None = None)` (reads `TEXT_LLM_MODEL` + `effective_text_llm_api_key`; uses deterministic fallback/error guard if unset in offline tests)
  - `compute_cost_inr(input_tokens: int, output_tokens: int, voice_seconds: float, settings: Settings) -> Decimal`
  - `Orchestrator`:
    - `async start_conversation(session: AsyncSession, shipment: Shipment, channel: str, is_eval: bool = False) -> tuple[Conversation, list[str]]` (checks `opt_outs`, sets initial language, inserts opener message + `timeline_events`)
    - `async handle_customer_message(session: AsyncSession, conversation_id: UUID, text: str, tms_client: TmsClient, model_override: Model | None = None) -> list[str]` (locks conversation row `SELECT ... FOR UPDATE`, enforces `opted_out` & `HUMAN_TAKEOVER`, runs pre-LLM guards → local address parser + pincode check → masked PydanticAI call → output promise filter → brand `allowed_actions` check → two-turn confirm / synchronous idempotent TMS write-back → updates token/cost + timeline)
    - `async send_reminder(session: AsyncSession, conversation_id: UUID) -> list[str]` (max 1 reminder; skips opted-out/human/resolved)
    - `async escalate_to_voice(session: AsyncSession, conversation_id: UUID) -> None`

- [ ] **Step 1: Write failing tests in `backend/tests/test_orchestrator.py`** (using `FakeTmsServer` + PydanticAI `TestModel` — also asserting the **prompt passed to the model contains zero raw phone/name/street address**!):
  - `test_two_turn_reattempt_confirms_then_writes_tms_synchronously()`
  - `test_two_turn_address_rejects_5_digit_pincode_then_accepts_corrected_pincode_and_never_leaks_address_to_llm()`
  - `test_stop_after_pending_action_clears_pending_opts_out_and_silences_future_turns()`
  - `test_abuse_after_pending_action_closes_politely_with_zero_writeback()`
  - `test_no_promise_refuses_discount_and_respects_brand_allowed_actions()`
  - `test_human_takeover_pauses_ai_until_released()`
  - `test_eval_conversation_uses_caller_key_and_computes_cost()`
- [ ] **Step 2: Run pytest (expect FAIL).**
- [ ] **Step 3: Implement `llm_agent.py`, `schemas.py`, `cost.py`, `brands.py`, and `orchestrator.py`.**
- [ ] **Step 4: Run pytest (expect PASS).**
- [ ] **Step 5: Commit** `feat: add model-agnostic PydanticAI agent and synchronous conversation orchestrator`.

---

### Task 7: FastAPI Surface, Auth Boundary, Exact `/api/eval/*` Hooks & WebSocket Hub

**Files:**
- Create: `backend/app/api/__init__.py`, `backend/app/api/auth.py`, `backend/app/api/ws_hub.py`
- Create: `backend/app/api/eval_routes.py`, `backend/app/api/ops_routes.py`, `backend/app/api/chat_routes.py`, `backend/app/api/webhook_routes.py`
- Create: `backend/app/main.py`
- Test: `backend/tests/test_api_eval.py`

**Interfaces:**
- Consumes: `Orchestrator`, `TmsClient`, `PostgresRateLimiter`, `seed_default_brands`, Task 1 crypto/config.
- Produces:
  - `create_app(tms_client_factory=None, llm_model_override=None) -> FastAPI`
  - **Exact Eval Hooks (gated solely by `ENABLE_EVAL_HOOKS=true`; `404` when `false`):**
    - `POST /api/eval/conversations` `{"awb", "tms_api_key"}` → `{"conversation_id", "messages": [{"text"}]}`
    - `POST /api/eval/conversations/{id}/messages` `{"text"}` → `{"messages": [{"text"}]}`
  - **Auth (when `OPS_API_TOKEN` is set):** `POST /api/auth/login` sets `HttpOnly; SameSite=Lax` cookie; `require_ops_auth` accepts Bearer or cookie on `/api/conversations*`, `/api/shipments*`, `/api/brands*`, `/api/metrics`, `/api/eval-report`, `/ws/ops`, `/ws/voice/{id}`.
  - **Customer Chat (UUID-scoped, no Ops token):** `POST /api/chat/spawn` (spawns sandbox NDR for demo if enabled), `GET /api/chat/{conversation_id}`, `POST /api/chat/{conversation_id}/messages`.
  - **TMS Webhook:** `POST /api/webhooks/tms` (optional `X-Webhook-Secret` check, upserts shipment `ON CONFLICT DO NOTHING` + starts conversation).
  - **Ops / Brand / Metrics:** `GET /api/conversations` (filters: `state`, `reason_code`, `language`, `brand`, `channel`, `q`), `GET /api/conversations/{id}`, `POST /api/conversations/{id}/{takeover|release|reply|voice-escalate}`, `GET /api/shipments/{awb}/timeline`, `GET/PUT /api/brands/{brand_name}`, `GET /api/metrics` (uses `PERCENTILE_CONT(0.5)`), `GET /api/eval-report`, `GET /api/health`.

- [ ] **Step 1: Write failing tests in `backend/tests/test_api_eval.py`**:
  - `test_eval_hooks_return_404_when_flag_disabled()`
  - `test_eval_hooks_exact_contract_and_sync_writeback()` (verifies exact JSON keys `conversation_id`, `messages: [{"text"}]`, and checks `FakeTmsServer` already contains the write before response returns!)
  - `test_ops_auth_protects_ops_routes_without_blocking_eval_or_webhook_or_chat()`
  - `test_webhook_and_poll_dedup_on_same_ndr_id()`
- [ ] **Step 2: Run pytest (expect FAIL).**
- [ ] **Step 3: Implement auth, WS hub, all 4 routers, and `main.py` (with PII-scrubbing middleware + startup brand seed).**
- [ ] **Step 4: Run pytest (expect PASS).**
- [ ] **Step 5: Commit** `feat: add FastAPI routes, exact eval hooks, auth boundary, and WS hub`.

---

### Task 8: Background Worker (`worker.py` — Polling + 1 Reminder + Voice Escalation)

**Files:**
- Create: `backend/app/worker.py`
- Test: `backend/tests/test_worker.py`

**Interfaces:**
- Consumes: `TmsClient`, `PostgresRateLimiter`, `Orchestrator`.
- Produces:
  - `async poll_once(session_factory, client: TmsClient, orchestrator: Orchestrator) -> int` (pages `GET /v1/ndr?status=open`, upserts new NDRs, starts conversations, returns newly ingested count)
  - `async run_timers_once(session_factory, orchestrator: Orchestrator, now_utc: datetime | None = None) -> tuple[int, int]` (sends 1 reminder for due `is_eval=False` conversations; escalates unanswered reminded `is_eval=False` conversations to `VOICE_ESCALATED`; **never touches `is_eval=True` or `opted_out=True` or `HUMAN_TAKEOVER`**)
  - `main()` async loop respecting `POLL_INTERVAL_SECONDS` with graceful shutdown.

- [ ] **Step 1: Write failing tests in `backend/tests/test_worker.py`**:
  - `test_poll_once_is_idempotent_across_reruns()`
  - `test_run_timers_sends_exactly_one_reminder_then_escalates_to_voice()`
  - `test_run_timers_strictly_skips_is_eval_opted_out_and_human_takeover()`
- [ ] **Step 2: Run pytest (expect FAIL).**
- [ ] **Step 3: Implement `worker.py`.**
- [ ] **Step 4: Run pytest (expect PASS).**
- [ ] **Step 5: Commit** `feat: add polling and single-reminder/voice-escalation background worker`.

---

### Task 9: Gemini Live Outbound Voice Bridge (Option 1) + PSTN Adapter Interface

**Files:**
- Create: `backend/app/voice/__init__.py`, `backend/app/voice/dialer.py`, `backend/app/voice/gemini_live.py`
- Modify: `backend/app/main.py` (register `/ws/voice/{conversation_id}`)
- Test: `backend/tests/test_voice.py`

**Interfaces:**
- Consumes: `Orchestrator`, `TmsClient`, `redact_for_llm`, `compute_cost_inr`, `require_ops_auth` cookie check.
- Produces:
  - `VoiceDialer` ABC (`async start_call(conversation_id: UUID) -> dict`)
  - `GeminiLiveWebDialer(VoiceDialer)` (creates WebSocket voice session metadata) & `PstnSipDialer(VoiceDialer)` (documented stub raising `NotImplementedError("PSTN adapter out of pilot scope; configure Exotel/Twilio media stream")`)
  - `build_masked_voice_system_instruction(shipment: Shipment, conversation: Conversation, brand: BrandConfig) -> str` (contains **zero** phone/name/raw street address!)
  - `/ws/voice/{conversation_id}` bidirectional WebSocket bridge (16 kHz PCM in / 24 kHz PCM out to Gemini Live via `google-genai` when `GEMINI_API_KEY` + `VOICE_LIVE_MODEL` are configured; clean structured JSON status/error frame if unconfigured; shares `check_pincode`, `propose_outcome`, `confirm_and_write_tms`, `opt_out_customer` tools; saves masked transcript + `voice_seconds` + INR cost + timeline events).

- [ ] **Step 1: Write failing tests in `backend/tests/test_voice.py`**:
  - `test_voice_system_instruction_contains_zero_pii()`
  - `test_voice_ws_rejects_opted_out_conversation_and_unauthenticated_when_token_set()`
  - `test_voice_ws_reports_unconfigured_cleanly_without_api_key()`
  - `test_voice_tool_confirm_writes_tms_idempotently_and_logs_cost()`
- [ ] **Step 2: Run pytest (expect FAIL).**
- [ ] **Step 3: Implement `dialer.py`, `gemini_live.py`, and mount `/ws/voice/{conversation_id}`.**
- [ ] **Step 4: Run pytest (expect PASS).**
- [ ] **Step 5: Commit** `feat: add Gemini Live outbound voice bridge and PSTN adapter boundary`.

---

### Task 10: G1 Eval Harness (`eval/run_eval.py`) & Accuracy/Cost Report

**Files:**
- Create: `eval/run_eval.py`
- Test: `backend/tests/test_eval_harness.py` (small synthetic 12-row test proving scoring math works without burning LLM tokens)

**Interfaces:**
- Consumes: `1797841775583-dellivery_pack_v1.1/sample_conversations.jsonl`, `Orchestrator`, `FakeTmsServer`.
- Produces:
  - CLI `uv run --directory backend python ../eval/run_eval.py --dataset ../1797841775583-dellivery_pack_v1.1/sample_conversations.jsonl --output ../eval/latest_report.json [--live]` (defaults to deterministic local + `TestModel` dry run when `--live` is omitted; records exact `TEXT_LLM_MODEL`, INR pricing rates, overall & per-language/per-action accuracy, `must_reject_pincode` rejection rate, `opt_out` stop rate, `no_promise` violations, `close_politely` zero-writeback rate, `no_reply` 1-reminder check, latency p50/p95, and **₹ cost per rescued shipment**).

- [ ] **Step 1: Write failing test in `backend/tests/test_eval_harness.py`** asserting scoring metrics over synthetic gold conversations including `must_reject_pincode`, `opt_out`, `close_politely`, `no_promise`, and `no_reply`.
- [ ] **Step 2: Run pytest (expect FAIL).**
- [ ] **Step 3: Implement `eval/run_eval.py` and run it on all 300 rows (`dry-run` mode) to verify 0 crashes and capture baseline metrics in `eval/latest_report.json`.**
- [ ] **Step 4: Run pytest (expect PASS).**
- [ ] **Step 5: Commit** `feat: add G1 300-conversation eval harness and cost report generator`.

---

### Task 11: React + Vite + Tailwind Frontend (Ops Console, WhatsApp Chat, Voice Demo, Brands, Eval)

**Files:**
- Create: `frontend/package.json`, `frontend/vite.config.ts`, `frontend/tsconfig.json`, `frontend/index.html`, `frontend/src/index.css`, `frontend/src/main.tsx`, `frontend/src/App.tsx`
- Create: `frontend/src/lib/api.ts`, `frontend/src/lib/types.ts`, `frontend/src/lib/useOpsSocket.ts`, `frontend/src/lib/useVoiceCall.ts`
- Create: `frontend/src/pages/OpsConsole.tsx`, `frontend/src/pages/CustomerChat.tsx`, `frontend/src/pages/BrandConfig.tsx`, `frontend/src/pages/EvalReport.tsx`
- Create: `frontend/src/components/MetricsBar.tsx`, `frontend/src/components/ConversationList.tsx`, `frontend/src/components/ChatThread.tsx`, `frontend/src/components/ShipmentTimeline.tsx`, `frontend/src/components/VoiceCallModal.tsx`, `frontend/src/components/LoginGate.tsx`

**Interfaces:**
- Consumes: All backend REST endpoints & `/ws/ops` + `/ws/voice/{id}` from Tasks 7 & 9.
- Produces: Production static build in `frontend/dist/` served by Nginx; clean responsive Ops Console with live filters, raw vs masked toggle, human takeover/release, manual reply, AI voice call launcher (Web Audio API 16kHz PCM capture / 24kHz playback), authentic WhatsApp-style customer chat with sandbox NDR launcher, G2 brand config editor, and G1 eval report view.

- [ ] **Step 1: Scaffold Vite + React + TypeScript + Tailwind CSS + `lucide-react` in `frontend/`.**
- [ ] **Step 2: Implement `lib/api.ts`, `types.ts`, `useOpsSocket.ts`, `useVoiceCall.ts`.**
- [ ] **Step 3: Build `OpsConsole`, `MetricsBar`, `ConversationList`, `ChatThread`, `ShipmentTimeline`, `VoiceCallModal`, `LoginGate`.**
- [ ] **Step 4: Build `CustomerChat` (WhatsApp-style), `BrandConfig`, `EvalReport`, and wire routing in `App.tsx`.**
- [ ] **Step 5: Run `npm --prefix frontend run build` and `npx --prefix frontend tsc --noEmit` (expect exit 0, zero TS/build errors).**
- [ ] **Step 6: Commit** `feat: add React Ops Console, WhatsApp-style chat, Gemini Live voice modal, and config/eval views`.

---

### Task 12: Docker Compose Full Stack + Nginx + M1 Discovery Note + Live TMS Sandbox Smoke Test

**Files:**
- Create: `backend/Dockerfile`, `frontend/Dockerfile`, `nginx/nginx.conf`
- Modify: `docker-compose.yml` (add `api`, `worker`, `nginx` with `depends_on` healthchecks, migration entrypoint, named `pgdata` volume)
- Create: `docs/discovery.md` (**M1 Discovery note, ≤ 2 pages:** users, today's spreadsheet/calling process, success metrics — RTO 31%→<24%, re-attempt >70%, median TTR <2h, <₹10/rescue — scope/non-scope, risks, PSTN adapter roadmap, week-1 rollout metrics, and wrong-reschedule ops-head explanation summary)
- Modify: `README.md` (architecture diagram, `.env` guide, quickstart, VPS HTTPS instructions with Caddy/Certbot, eval hook contract, live TMS test guide)

- [ ] **Step 1: Write `backend/Dockerfile`, `frontend/Dockerfile`, `nginx/nginx.conf`, and finalize `docker-compose.yml`.**
- [ ] **Step 2: Build & boot full stack (`docker compose up -d --build`) and verify `GET http://localhost/api/health` + frontend HTTP 200.**
- [ ] **Step 3: Run live TMS sandbox smoke test** against `https://d2fx6o52qv8n2b.cloudfront.net`:
  - Create ephemeral tenant key via `POST /v1/sandbox/tenants`
  - Spawn fresh NDRs via `POST /v1/sandbox/ndr` (`CUSTOMER_NOT_REACHABLE`, `ADDRESS_ISSUE`, `COD_NOT_READY`)
  - Hit our running `POST /api/eval/conversations` and `POST /api/eval/conversations/{id}/messages`
  - Verify `GET /v1/shipments/{awb}` on the real TMS sandbox shows the written outcome with zero duplicate entries!
  - Verify `GET http://localhost/api/metrics` and visually check Ops Console + WhatsApp chat in browser/Playwright if desired.
- [ ] **Step 4: Run full `backend` test suite (`uv run --directory backend pytest -v`) and write `docs/discovery.md` + `README.md`.**
- [ ] **Step 5: Verify `git status` confirms `1797841775583-dellivery_pack_v1.1/` and `.env` are untracked/ignored.**
- [ ] **Step 6: Commit** `feat: add Docker Compose stack, Nginx config, M1 discovery note, and docs`.
