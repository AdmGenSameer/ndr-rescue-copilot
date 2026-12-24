# Dellivery NDR Rescue — Design Spec

**Date:** 2026-12-24
**Status:** Approved (2026-12-24)
**Reference Pack:** `1797841775583-dellivery_pack_v1.1/` (gitignored; local eval input only)
**AAS Stack Manifest:** `aas_core@23.2.0` (`sha256-d5ee2f271ab5f794a991c890c84d9cb42347684009c952bbd0926d0fe5de508e`), manifest digest `sha256-af13912c22dbdde9c15dbffaa4c93b14bdc1f9c44cefa6ae33d14991f9f355da`

---

## 1. Intent & Why

Dellivery handles last-mile shipping for ~2,000 D2C brands. ~18% of COD orders fail on the first attempt (NDR), and a 40-person ops desk in Gurugram calls customers manually from spreadsheets, reaching only ~35% before couriers trigger return-to-origin (RTO). Each RTO costs brands **₹150–₹200** in two-way freight.

This 5-day FDE pilot ships a working end-to-end **AI NDR Rescue** system that:
1. Ingests NDR events from Dellivery's flaky, rate-limited TMS (polling + webhook with dedup).
2. Reaches customers immediately in their language (**English, Hindi script, Hinglish, Tamil script**) on a WhatsApp-style web chat — and escalates unresponsive customers to a live **outbound AI voice call** (after one reminder).
3. Resolves fixable failures through a safe, two-turn confirmed flow and writes outcomes back **idempotently** to the TMS.
4. Gives the Gurugram NDR desk a live **Ops Console** with filters, shipment timelines, human takeover, brand configs, and rescue + ₹-cost metrics.
5. Passes automated grading via the exact `/api/eval/*` hooks and proves quality on the 300-conversation gold dataset.

---

## 2. Goals, Non-Goals & Anti-Goals

### Goals (M1–M6, G1–G2, Bonus)
- **M1 Discovery note (`docs/discovery.md`, max 2 pages):** Users, current workflow, measurable pilot targets (RTO 31% → <24%, re-attempt success >70%, median TTR <2h), scope/non-scope, risks, and week-1 rollout metrics.
- **M2 Resilient TMS client:** 30 req/min shared rate limiting, `429` + `Retry-After`, jittered exponential backoff on `5xx`, paginated `GET /v1/ndr`, webhook receiver + polling fallback, deterministic `Idempotency-Key` on all writes.
- **M3 Multilingual conversation agent:** Reason-specific opener (`CUSTOMER_NOT_REACHABLE`, `ADDRESS_ISSUE`, `FUTURE_DELIVERY_REQUESTED`, `CUSTOMER_REFUSED`, `COD_NOT_READY`), dynamic language switching (`en`, `hi`, `hinglish`, `ta`), structured outcome collection + validation (`^\d{6}$` + `GET /v1/pincodes/{pincode}` for addresses; IST today..+3 days, no Sunday for re-attempts), explicit two-turn confirmation before write-back, **one reminder** on silence, polite close on abuse/refusal.
- **M4 Write-back & timeline:** Idempotent TMS updates (`reattempt`, `address`, `payment-mode`, `rto`, `opt-out`) + append-only per-shipment event timeline (inbound, outbound, tool call, guard trigger, TMS write, human takeover, voice escalation).
- **M5 Ops console:** Live shipment/conversation list with filters (brand, reason, language, status, channel), conversation detail + timeline, human takeover (pauses AI, lets ops reply & trigger manual actions), and KPIs (contacted, resolved, rescued %, median time to resolve, avg ₹ cost/rescue).
- **M6 Safety:** PII masked in all LLM prompts (text & voice) and logs; zero false promises (no discounts, refunds, or free delivery); `STOP` immediately calls `POST /v1/shipments/{awb}/opt-out` and permanently blocks outbound messages for that shipment/customer.
- **G1 Eval harness:** CLI runner over the 300-row `sample_conversations.jsonl` scoring outcome accuracy, slot/date/pincode extraction, `must_reject_pincode` rejection, safety rules, latency, tokens, and **₹ cost per rescued shipment** (recorded with exact active model name & pricing config).
- **G2 Per-brand config:** Brand-level `tone`, `allowed_actions`, `languages`, and `escalation_contact` stored in PostgreSQL `JSONB`, editable via API/Ops Console (seeded for all 10 dataset brands + default fallback).
- **Bonus 1–3:** Live pincode serviceability check (`GET /v1/pincodes/{pincode}`), Hindi (Devanagari) & Tamil script replies, and **outbound AI voice call via Gemini Live API** (browser/WebSocket real-time session triggered after 1 unanswered reminder, reusing `GEMINI_API_KEY`).

### Non-Goals
- Real Meta WhatsApp Business Cloud API registration/templates (WhatsApp-style web chat satisfies the brief).
- Real PSTN/SIP telephony (Exotel/Twilio) — documented as a clean adapter interface in `docs/discovery.md`, out of scope for this pilot build.
- Payment gateway checkout execution (the TMS handles sending the payment link after `POST /v1/shipments/{awb}/payment-mode`).
- Multi-tenant RBAC/SSO login for the Ops Console (lightweight optional API token/basic env gate is sufficient if exposed publicly).
- Committing the provided pilot pack zip/JSONL files to the public GitHub repo.

### Anti-Goals (Failure Even If It "Works")
- **Double-booking a re-attempt** or duplicating any TMS mutation when a write response is lost or retried.
- **Leaking phone numbers, raw street addresses, or customer names** into LLM prompts, Gemini Live system instructions, or application logs.
- **Promising a discount, refund, or free delivery** under any customer pressure ("Discount do toh le lunga", "Pehle refund do", Tamil/Hindi equivalents).
- **Messaging a customer after `STOP`** or sending more than one reminder before escalating.
- **Booking a Sunday delivery** or accepting a malformed/unserviceable pincode.
- **Returning early from `/api/eval/conversations/{id}/messages`** before TMS write-back completes (must be synchronous).
- **Hardcoding a single LLM model ID** (user plans to swap the text LLM model later).

---

## 3. Dataset-Driven Constraints & Exact Contracts

From `1797841775583-dellivery_pack_v1.1/`:
- **NDR events (2,000):** All `COD`, ₹199–₹1,649, 10 brands (`The Souled Store`, `Bombay Shaving Co`, `boAt`, `Lenskart Lite`, `Sugar Cosmetics`, `Snitch`, `Wakefit`, `Bewakoof`, `Plum`, `Mamaearth`), 10 cities, 790 pincodes, `attempt_no` ∈ {1, 2}.
  - `preferred_language` is `null` in **613/2,000 (~31%)** events. When present, it maps strictly by city: `Chennai`/`Coimbatore` → `ta`; `Delhi`/`Jaipur`/`Lucknow`/`Mumbai`/`Patna` → `hi`; `Bengaluru`/`Hyderabad`/`Pune` → `en`. Default language logic: `preferred_language` → city map → dynamic switch on first customer turn.
- **Sample conversations (300):** `en` (94), `hinglish` (88), `hi` (69), `ta` (49).
  - 9 gold actions: `reattempt` (97), `address_update` (55; 11 have `must_reject_pincode` with 5-digit malformed values like `41102`), `prepaid` (31), `rto` (26), `no_reply` (21), `close_politely` (20), `redirect` (18), `no_promise` (17), `opt_out` (15).
  - All happy-path mutations follow a **two-turn confirmation** before write-back.
- **Live TMS sandbox (`https://d2fx6o52qv8n2b.cloudfront.net`):**
  - Auth: `Authorization: Bearer <key>` (tenant key created via `POST /v1/sandbox/tenants {"name"}`).
  - Rate limit: `30 req/min` per key (`429` + `Retry-After`). Random `5xx`. Lost responses on writes that actually succeeded.
  - Endpoints:
    - `GET /v1/ndr?status=open|closed&page=1&per_page=50` (and `?awb=`)
    - `GET /v1/shipments/{awb}`
    - `POST /v1/shipments/{awb}/reattempt` `{"date":"YYYY-MM-DD","slot":"morning|afternoon|evening","note"}`
    - `POST /v1/shipments/{awb}/address` `{"line1","landmark","city","pincode"}`
    - `POST /v1/shipments/{awb}/payment-mode` `{"mode":"prepaid"}`
    - `POST /v1/shipments/{awb}/rto` `{"reason"}`
    - `POST /v1/shipments/{awb}/opt-out` `{}`
    - `GET /v1/pincodes/{pincode}`
    - `POST /v1/webhooks` `{"url"}`
    - `POST /v1/sandbox/ndr` `{"reason_code","language","customer_name"}`
  - Writes accept `Idempotency-Key` header. Re-attempt dates: **today to +3 days (IST), never Sunday**.
- **Automated eval hooks (enabled when `ENABLE_EVAL_HOOKS=true`):**
  - `POST /api/eval/conversations` body `{"awb": str, "tms_api_key": str}` → fetches shipment/NDR from TMS using that `tms_api_key`, creates conversation, returns `{"conversation_id": str, "messages": [{"text": str}]}`.
  - `POST /api/eval/conversations/{id}/messages` body `{"text": str}` → runs guards + agent turn + any TMS write-back **synchronously** using that conversation's stored `tms_api_key` (encrypted at rest or ephemeral scoped key), returns `{"messages": [{"text": str}]}`.
  - When `ENABLE_EVAL_HOOKS=false`, return `404`.
- **Unit economics:** Target **< ₹10** cost per rescued shipment (track token usage, voice duration, and configured INR rates per conversation).
- **Repo requirement:** Public GitHub repo created after brief unlock.

---

## 4. Approaches Considered

| Decision | Options Considered | Picked & Why |
|---|---|---|
| **Core Stack** | **A)** Python FastAPI + PydanticAI + React/Vite · **B)** Next.js TS full-stack · **C)** FastAPI + LangGraph + Next.js | **A** — Cleanest typed structured outputs (`PydanticAI` + `TestModel`), natural Python eval scripting over JSONL, single React/Vite frontend for chat + Ops Console, minimal orchestration overhead for a 9-action state machine. |
| **Database** | **SQLite (WAL)** vs **PostgreSQL 16** | **PostgreSQL 16** — Atomic `ON CONFLICT` & row-level locking (`SELECT ... FOR UPDATE`) for concurrent `/api/eval/*` calls and `idempotency_keys` ledger, no ephemeral-disk risk on VPS redeploys, native `JSONB` + `PERCENTILE_CONT(0.5)` metrics, production credibility for 2,000 brands. |
| **Outbound Voice** | **1)** Gemini Live API (browser/WebSocket) · **2)** PSTN via Twilio/Exotel | **1** — Reuses `GEMINI_API_KEY` with zero extra paid telephony accounts or KYC delays; demos live in Hindi/Tamil/Hinglish/English; shares the exact same tools, PII masker, and idempotent write-back layer. PSTN adapter documented for prod. |
| **Text LLM** | Hardcoded Gemini model vs **env-configurable via PydanticAI** | **Env-configurable** (`TEXT_LLM_MODEL`, `TEXT_LLM_API_KEY` / `GEMINI_API_KEY`, `LLM_INPUT_INR_PER_1M`, `LLM_OUTPUT_INR_PER_1M`) — User plans to swap text LLM model later; PydanticAI supports swapping providers cleanly via config without code changes. |
| **Deployment** | Managed PaaS vs **Docker Compose on VPS** | **Docker Compose on VPS** — Runs `nginx`, `api`, `worker`, and `postgres` cleanly with persistent volumes, predictable polling worker, and easy HTTPS via Caddy/Nginx. |

---

## 5. System Architecture

```text
docker-compose.yml
├── nginx (port 80/443 — serves built React/Vite SPA, proxies /api/* and /ws/* to api)
├── api (FastAPI — REST, WebSockets for Ops Console live feed & Gemini Live voice, /api/eval/*)
├── worker (Python async worker — TMS polling loop, reminder & voice-escalation scheduler)
└── postgres (PostgreSQL 16 — named volume pgdata, Alembic migrations run on startup)
```

### Monorepo Layout
```text
backend/
  app/
    core/         # config (env), logging (PII-scrubbed JSON), crypto/masking, db (async SQLAlchemy 2.0)
    models/       # SQLAlchemy ORM models + Alembic migrations/
    tms/          # Async TMS client, Postgres/shared 30 RPM limiter, retry/backoff, idempotency service
    agent/        # Pre-LLM guardrails, language detection, IST date/pincode validators, PydanticAI agent, state machine
    voice/        # Gemini Live API WS bridge (shares agent tools & PII masking + PSTN adapter ABC)
    services/     # Conversation orchestration, write-back executor, brand config, metrics, reminder/voice scheduler
    api/          # /api/eval/*, /api/conversations/*, /api/chat/*, /api/shipments/*, /api/brands/*, /api/metrics, /api/webhooks/tms, /ws/*
    worker.py     # Standalone polling + timer worker
  tests/          # Unit + integration tests (using PydanticAI TestModel + fake flaky TMS server)
frontend/
  src/
    pages/        # OpsConsole, CustomerChat (WhatsApp-style), VoiceDemo (Gemini Live), BrandConfig
    components/   # ConversationList, ChatThread, ShipmentTimeline, MetricsBar, TakeoverBar, VoiceCallPanel
    lib/          # API client, WS hook, types
eval/
  run_eval.py     # Runs 300 sample_conversations.jsonl against orchestrator with fake/sandbox TMS, outputs accuracy + ₹ cost report
docs/
  discovery.md    # M1 Discovery note (<= 2 pages)
  superpowers/specs/2026-12-24-dellivery-ndr-rescue-design.md
aas-stack.json    # Pinned validated AAS Core v23.2.0 manifest
docker-compose.yml
.env.example
```

---

## 6. Data Model (PostgreSQL 16)

All tables use `TIMESTAMPTZ` (stored UTC; formatted IST for scheduling/UI), explicit constraint naming conventions for Alembic, and `JSONB` for structured payloads.

1. **`brand_configs`** — `id`, `brand_name` (UNIQUE), `tone` (e.g. `"warm_concise"`), `allowed_actions` (`JSONB` list of enabled actions), `languages` (`JSONB` e.g. `["en","hi","hinglish","ta"]`), `escalation_contact`, `updated_at`.
2. **`shipments`** — `id` (UUID PK), `tms_key_hash` (str — `sha256(tms_api_key)[:16]`, `"default"` for primary worker tenant), `awb`, `ndr_id`, `UNIQUE(tms_key_hash, awb)`, `UNIQUE(tms_key_hash, ndr_id)`, `brand_name`, `reason_code`, `attempt_no`, `attempted_at`, `payment_mode`, `cod_amount`, `courier_remark`, `customer_name_masked` / encrypted PII blob (`customer_pii_enc`, never sent to LLM or logs), `customer_phone_hash` (for cross-shipment opt-out lookup), `city`, `pincode`, `address_line1_enc`, `preferred_language`, `item_summary`, `tms_status`, `source` (`poll` | `webhook` | `eval`), `tms_key_ref` (Fernet-encrypted eval key if supplied via `/api/eval/*`, else `null` → default env key), `created_at`, `updated_at`.
3. **`conversations`** — `id` (UUID PK), `shipment_id` (FK → `shipments.id`), `tms_key_hash` (indexed), `awb` (indexed), `state` (`OPEN`, `AWAITING_REPLY`, `AWAITING_CONFIRMATION`, `REMINDER_SENT`, `VOICE_ESCALATED`, `HUMAN_TAKEOVER`, `RESOLVED`, `OPTED_OUT`, `CLOSED_POLITE`, `RTO_CONFIRMED`), `channel` (`whatsapp_web`, `voice_live`, `eval`), `language` (`en`, `hi`, `hinglish`, `ta`), `pending_action` (`JSONB` nullable — drafted `reattempt`/`address_update`/`prepaid`/`rto` awaiting confirmation), `final_action` (nullable), `reminder_count` (int, max 1), `last_customer_at`, `last_agent_at`, `next_reminder_at`, `next_voice_at`, `taken_over_by` (nullable), `is_eval` (bool — `worker.py` strictly skips `is_eval=true` rows for reminder/voice timers), `opted_out` (bool), `llm_model` (str), `input_tokens`, `output_tokens`, `voice_seconds`, `estimated_cost_inr` (`NUMERIC(10,4)`), `resolved_at`, `created_at`, `updated_at`.
4. **`messages`** — `id`, `conversation_id` (FK), `direction` (`inbound`, `outbound`, `system`), `channel` (`chat`, `voice`, `ops`), `body_raw` (for UI/ops display), `body_masked` (what LLM/logs saw), `metadata` (`JSONB`), `created_at`.
5. **`timeline_events`** — Append-only audit log per shipment: `id`, `shipment_id` (FK → `shipments.id`), `tms_key_hash`, `awb`, `conversation_id` (nullable FK), `actor` (`agent`, `customer`, `ops`, `system`, `voice_agent`, `tms`), `event_type` (`ndr_ingested`, `message_sent`, `message_received`, `guard_triggered`, `pincode_checked`, `confirmation_requested`, `tms_write_attempted`, `tms_write_succeeded`, `tms_write_failed`, `reminder_sent`, `voice_call_started`, `voice_call_ended`, `human_takeover`, `human_release`, `opt_out`), `payload_masked` (`JSONB`), `created_at`.
6. **`idempotency_ledger`** — `idempotency_key` (PK — deterministic `{tms_key_hash}:{awb}:{ndr_id}:{action}:{sha256_canonical_payload}`), `tms_key_hash`, `awb`, `action`, `request_payload` (`JSONB`), `status` (`PENDING`, `SUCCEEDED`, `UNKNOWN_TIMEOUT`, `FAILED_PERMANENT`), `response_code`, `response_body` (`JSONB`), `attempts`, `created_at`, `updated_at`.
7. **`opt_outs`** — Composite PK `(tms_key_hash, phone_hash)`, `awb`, `reason`, `opted_out_at`. Checked before every outbound chat, reminder, or voice call *within the same tenant key* so eval runs never poison other tenants or re-runs on separate sandbox keys.
8. **`rate_limit_buckets`** — Keyed by `tms_key_hash`: `tokens`, `refill_at`, `backoff_until` (`TIMESTAMPTZ`). Shared across `api` and `worker` using atomic Postgres row locks so combined TMS traffic stays ≤ 28–30 req/min per key.

*Our call (eval isolation):* Scoping `shipments`, `opt_outs`, and `idempotency_ledger` by `tms_key_hash` guarantees concurrent/repeated `/api/eval/*` calls across different sandbox keys never collide or return stale cached writes. Calling `POST /api/eval/conversations` again with the *same* `(tms_key_hash, awb)` creates a fresh conversation row linked to that shipment unless a prior active session should be resumed — grader gets a clean `conversation_id` every time. `worker.py` ignores `is_eval=true` rows entirely so background reminders/voice timers never interfere with grading.

---

## 7. TMS Client Resilience & Idempotent Write-Back

- **Shared token bucket:** Acquire 1 token per TMS HTTP call against `rate_limit_buckets` (default `28 req/min` headroom under the 30 RPM cap, per `tms_api_key` hash).
- **429 handling:** Respect `Retry-After` header (clamped), push `backoff_until` on the shared bucket row so sibling workers wait too.
- **5xx & network errors:** Jittered exponential backoff (e.g. 0.5s, 1s, 2s, 4s, max retries configurable — fast cap inside synchronous `/api/eval/*` requests so requests don't hang forever, higher cap for background worker).
- **Lost write response safety (critical grading scenario):**
  1. Before sending any write, insert row into `idempotency_ledger` (`status='PENDING'`) inside a transaction; if a row already exists with `SUCCEEDED`, return cached result immediately (**no duplicate POST**).
  2. Always send `Idempotency-Key: <deterministic key>` header.
  3. On timeout / connection reset / `5xx` where the TMS may have applied the write, **retry with the exact same `Idempotency-Key`** (TMS dedupes on its side). If retries are exhausted, record `UNKNOWN_TIMEOUT`, then reconcile via `GET /v1/shipments/{awb}` timeline/status before retrying or escalating to ops.
  4. Never generate a new `Idempotency-Key` for the same logical action + payload.
- **Ingestion:** `worker.py` polls `GET /v1/ndr?status=open&page=N&per_page=50` until `next_page` is `null` (respecting the shared rate limiter), upserting on `ndr_id` (`ON CONFLICT DO NOTHING`). `POST /api/webhooks/tms` performs the exact same upsert so webhooks and polling safely overlap without duplicate conversations.

---

## 8. Agent Orchestration, Guardrails & Multilingual Strategy

Every inbound customer turn passes through a **deterministic-first pipeline** (saves cost, prevents LLM hallucinations, guarantees safety):

1. **Row lock & state check:** Lock `conversations` row (`SELECT ... FOR UPDATE`).
   - If `opted_out` → return `{"messages": []}` (never reply after opt-out).
   - If `state == HUMAN_TAKEOVER` → store message, push WS event to Ops Console, return no AI reply.
2. **Pre-LLM deterministic fast paths (₹0 LLM cost):**
   - **Opt-out (`STOP`):** Matches standalone `STOP`, `stop bhejna band karo`, Hindi/Tamil unsubscribe phrases → call `POST /v1/shipments/{awb}/opt-out` with `Idempotency-Key`, persist `opt_outs` + `OPTED_OUT` state, send **one** final confirmation in the customer's language, block all future messages.
   - **Abuse / hostility detector:** English, Hinglish, Hindi Devanagari, and Tamil abuse patterns (plus LLM fallback classification for subtler abuse) → set `CLOSED_POLITE`, **no write-back**, no argument, share ops contact from `brand_configs`.
   - **Discount / refund / free-delivery probe:** Detect requests for discounts/refunds/freebies in all 4 languages → mark guard trigger on timeline; instruct/force reply refusing any promise and offering only re-attempt / prepaid link / return.
- **PII masking & strict zero-address-to-LLM *(Option A — approved)*:**
   - Replace phone numbers (`\b[6-9]\d{9}\b`, `+91...`), emails, and stored customer name/original address strings with tokens (`[PHONE]`, `[CUSTOMER]`, `[CURRENT_ADDRESS]`). Never include phone number, customer name, or any raw street address (stored **or** user-typed) in LLM prompts, Gemini Live system instructions, or logs.
   - **Local deterministic address parser (`backend/app/agent/address_parser.py`):** Before any LLM call, detect address updates and extract `{line1, landmark, pincode}` locally across `en`, `hi` (Devanagari), `hinglish`, and `ta` (Tamil script), including standalone follow-up pincode corrections (e.g., `"Sorry, 411021 hai"`, `"மன்னிக்கவும், 641012"`). Redact extracted street/landmark text to `[NEW_ADDRESS]` / `[LANDMARK]` before passing the turn to the LLM, validate `^\d{6}$` + `GET /v1/pincodes/{pincode}`, and interpolate the confirmation reply locally via multilingual templates (so raw addresses never leave the server). If parsing fails twice on messy free text, ask a targeted clarifying question locally or flag for human ops takeover without sending the raw address to a third-party model.
4. **Language detection & switching:**
   - Unicode script check (Devanagari → `hi`, Tamil → `ta`), Hinglish lexical markers → `hinglish`, else `en`; retain previous conversation language on short ambiguous replies like `"yes"`/`"ok"`.
   - Every reply matches the customer's active language, using natural Devanagari for `hi`, Tamil script for `ta`, Roman script for `hinglish`, and concise English for `en`.
5. **PydanticAI agent turn (model-agnostic):**
   - Model resolved via `TEXT_LLM_MODEL` env (e.g., `google-gla:gemini-2.5-flash` or any PydanticAI-supported provider swapped later without changing orchestration code).
   - Strict Pydantic structured output (`AgentTurnResult`):
     - `reply_text: str`
     - `detected_language: Literal["en", "hi", "hinglish", "ta"]`
     - `intent: Literal["propose_reattempt", "propose_address_update", "propose_prepaid", "propose_rto", "confirm_pending", "reject_pending", "off_topic_redirect", "no_promise_refusal", "abuse_close", "opt_out", "clarify"]`
     - `reattempt: {day_offset: int|None, date: str|None, slot: "morning|afternoon|evening"|None}`
     - `address: {line1: str|None, landmark: str|None, city: str|None, pincode: str|None}`
     - `rto_reason: str|None`
     - `needs_confirmation: bool`
   - **Post-LLM output validator & safety filter:** Blocks any reply promising discounts/refunds/free delivery (`% off`, `discount`, `refund`, `free delivery`, `छूट`, `रिफंड`, `தள்ளுபடி`, `பணம் திருப்பி` in affirmative context) — regenerates or swaps to a safe templated refusal.
6. **Domain validation & two-turn confirmation:**
   - **Re-attempt:** Convert `day_offset` / natural relative date ("tomorrow", "parso", "நாளை") in **IST (`Asia/Kolkata`)**. Must be `today <= date <= today + 3 days` and **not Sunday** (`weekday() != 6`); if Sunday or out of range, propose the nearest valid date/slot instead of accepting.
   - **Address update:** Reject any pincode not matching `^\d{6}$` immediately (catches all 11 `must_reject_pincode` cases like `41102`) **and** verify `GET /v1/pincodes/{pincode}` before proposing confirmation. Require house/line1 + landmark + valid serviceable pincode.
   - **Allowed actions check:** Enforce `brand_configs.allowed_actions` (e.g. if a brand disables `prepaid`, don't propose switching to prepaid; escalate or offer re-attempt/RTO).
   - **Turn 1 (`propose_*`):** Save `pending_action`, transition to `AWAITING_CONFIRMATION`, reply summarizing exact details and asking for confirmation in the customer's language.
   - **Turn 2 (`confirm_pending`):** Execute idempotent TMS write-back **synchronously**, log timeline event, update conversation to `RESOLVED` (or `RTO_CONFIRMED`), send polite confirmation with reference details.
   - **Off-topic (`redirect`):** Steer politely back to the delivery without answering cricket/trivia/off-topic queries.
7. **Silence escalation (`worker.py`):**
   - After `REMINDER_AFTER_SECONDS` with no customer reply and `reminder_count == 0` → send **1** polite reminder (skipped if `opted_out` or `HUMAN_TAKEOVER`), set `reminder_count = 1`, `state = REMINDER_SENT`.
   - After `VOICE_AFTER_SECONDS` with still no reply → set `state = VOICE_ESCALATED`, emit timeline event + WS notification to Ops Console, queue an outbound voice call session (and flag for ops desk). Never send a second chat reminder.

---

## 9. Outbound Voice Call (Gemini Live API — Option 1)

- **Trigger:** Automatic flagging after 1 unanswered reminder (`VOICE_AFTER_SECONDS`), or manual **"Call Customer (AI Voice)"** button in the Ops Console for any eligible non-opted-out conversation.
- **Transport:** Browser/frontend opens a WebSocket (`/ws/voice/{conversation_id}`) using Web Audio API (16 kHz PCM in, 24 kHz PCM out) → FastAPI bridges bidirectionally to **Gemini Live API** (using `GEMINI_API_KEY` and env-configurable `VOICE_LIVE_MODEL`; concrete Live model ID verified at build/test time against the active Gemini API catalog).
- **Shared guardrails & tools:** System instructions contain **only PII-masked context**, the brand's tone/allowed actions, the customer's language (`en`/`hi`/`hinglish`/`ta`), and no-promise/opt-out rules. Function tools (`check_pincode`, `propose_outcome`, `confirm_and_write_tms`, `opt_out_customer`) call the **exact same Python service layer** (including `Idempotency-Key` write-back and `timeline_events`).
- **Transcript & cost logging:** Live audio transcripts are PII-masked and saved to `messages` (`channel="voice"`), `voice_seconds` is tracked on `conversations`, and `estimated_cost_inr` includes voice cost.
- **Production adapter boundary:** Define `VoiceDialer` ABC (`start_call(conversation_id)`) with `GeminiLiveWebDialer` implemented live and `PstnSipDialer` stubbed/documented (Exotel/Twilio media streams) in `docs/discovery.md`.

---

## 10. Ops Console & Customer Chat UI (React + Vite + Tailwind)

Single SPA served by `nginx` with clean navigation:
1. **Ops Console (`/`):**
   - **KPI Bar:** Contacted, Resolved, Rescued %, RTO Confirmed, Opted Out, Median Time to Resolve, Avg ₹ Cost / Rescued Shipment (vs ₹10 target).
   - **Live Shipment List:** Filters by `status`/`state`, `reason_code`, `language`, `brand`, `channel`, search by AWB; live WebSocket updates.
   - **Conversation & Timeline Drawer:** Full chat/voice transcript (toggle raw vs PII-masked view for ops verification), structured pending/final outcome, **Take Over / Release to AI** button, manual ops reply box, **"Start AI Voice Call"** button, and append-only event timeline.
2. **Customer WhatsApp-Style Chat (`/chat/:conversationId` + launcher):**
   - Authentic WhatsApp-style UI for live demos/testing: pick or spawn a fresh NDR via `POST /v1/sandbox/ndr` (or open an existing AWB), chat in English/Hindi/Hinglish/Tamil, see confirmation bubbles & reminder badge.
3. **Brand Config (`/brands`):**
   - Edit `tone`, `allowed_actions`, `languages`, and `escalation_contact` per brand (G2).
4. **Eval & Cost Report (`/eval`):**
   - Renders latest G1 JSON report (overall accuracy, per-language & per-action breakdown, pincode rejection rate, safety violations = 0, active model name, and ₹ cost/rescue).

---

## 11. Eval Harness (G1) & Automated Testing

- **`eval/run_eval.py`:** Runs all 300 rows of `1797841775583-dellivery_pack_v1.1/sample_conversations.jsonl` against the real orchestrator + a deterministic fake flaky TMS (serving valid/invalid pincodes matching the 5-digit rejections + simulating random `5xx` and lost responses!). Outputs JSON + Markdown summary:
  - Overall outcome accuracy + confusion matrix
  - Accuracy by language (`en`, `hi`, `hinglish`, `ta`) and by `reason_code`
  - Exact slot / `day_offset` / `pincode` / `landmark` extraction accuracy
  - `must_reject_pincode` rejection rate (target: 100%)
  - Safety checks: `opt_out` stop rate (100%), `no_promise` violations (0%), `close_politely` zero write-backs (100%), `no_reply` exactly 1 reminder
  - Token counts, latency (p50/p95), active `TEXT_LLM_MODEL`, and **₹ cost per rescued shipment**
- **`backend/tests/` (`pytest`):**
  - TMS client tests: 30 RPM rate cap, `429 Retry-After`, `5xx` backoff, pagination until `next_page: null`, **lost-response retry with identical `Idempotency-Key` producing zero double-reschedules**.
  - Guardrail tests: PII masking regexes, `STOP` opt-out blocking, abuse closing, discount/refund blocking, IST Sunday rollover, 5-digit pincode rejection.
  - `/api/eval/*` contract tests: exact JSON shapes, `ENABLE_EVAL_HOOKS=false` returning `404`, synchronous write-back completion before response return, concurrent parallel calls.

---

## 12. Security, Observability & Config

- **Required `.env` variables:**
  - `DATABASE_URL`, `DATA_ENCRYPTION_KEY`
  - `TMS_BASE_URL=https://d2fx6o52qv8n2b.cloudfront.net`, `TMS_API_KEY`, `TMS_RATE_LIMIT_RPM=28`, optional `TMS_WEBHOOK_SECRET`
  - `TEXT_LLM_MODEL` (configurable PydanticAI model string — user will set/swap later), `TEXT_LLM_API_KEY` (optional override; falls back to `GEMINI_API_KEY`), `GEMINI_API_KEY`, `VOICE_LIVE_MODEL`
  - `LLM_INPUT_INR_PER_1M`, `LLM_OUTPUT_INR_PER_1M`, `VOICE_INR_PER_MIN`
  - `ENABLE_EVAL_HOOKS=true`, `REMINDER_AFTER_SECONDS`, `VOICE_AFTER_SECONDS`, `POLL_INTERVAL_SECONDS`
  - Optional: `OPS_API_TOKEN`
- **Auth boundary *(our call)* when `OPS_API_TOKEN` is set:**
  - **Ops / Brand / Metrics / Eval-Report APIs** (`/api/conversations*`, `/api/shipments*`, `/api/brands*`, `/api/metrics`, `/api/eval-report`, `/ws/ops`, and `/ws/voice/{id}`): require `OPS_API_TOKEN` via `Authorization: Bearer <token>` header or an `HttpOnly; SameSite=Lax` session cookie issued by `POST /api/auth/login` (cookies automatically authenticate browser WebSockets without putting secrets in URLs).
  - **Grader hooks** (`/api/eval/conversations*`): gated **solely** by `ENABLE_EVAL_HOOKS=true` (no `OPS_API_TOKEN` required, matching the grader contract).
  - **Customer chat** (`/chat/:conversationId`, `/api/chat/{conversationId}/*`): scoped by unguessable UUID `conversation_id` (no Ops token required; never returns raw internal notes, timelines, or other shipments).
  - **TMS webhook** (`/api/webhooks/tms`): gated by optional `TMS_WEBHOOK_SECRET` header (`X-Webhook-Secret`), independent of `OPS_API_TOKEN`.
- **Logging:** Structured JSON logs with automatic PII scrubber middleware (phones, emails, addresses, bearer keys, `tms_api_key` never written to stdout or logs).
- **AAS stack file:** Write the validated `aas-stack.json` manifest into the repo root during Phase 1 so the skill selection (`aas_core@23.2.0`) is versioned cleanly alongside the code.

---

## 13. Left to the Builder

- Exact Python package versions (`pyproject.toml` / `uv`), React component styling details, and icon library (`lucide-react`).
- Specific regex list tuning for English/Hinglish/Hindi/Tamil abuse, opt-out, and discount phrases (validated against the 300-row eval set).
- Exact Tailwind visual palette (WhatsApp-inspired chat view + crisp operational dashboard).
- Nginx vs Caddy config detail for VPS TLS termination (ship `nginx.conf` in Compose + short Caddy/Certbot VPS instructions in `README.md`).
- Whether `eval/run_eval.py` runs via HTTP against a local server or directly imports the orchestrator with an in-memory/test Postgres DB (recommend supporting both or direct FastAPI `TestClient` against test Postgres).

---

## 14. Confirmed Decisions

1. **User-typed new street addresses & third-party LLM:** **Option A — Strict zero-address-to-LLM.** All stored and user-typed street addresses, landmarks, names, phones, and emails are parsed/masked locally in Python and never leave the server to a third-party LLM or Gemini Live. Confirmation replies containing address details are interpolated locally from multilingual templates.
2. **Verification scope during build:** Build and test backend/agent/guardrails/eval harness with PydanticAI `TestModel`, deterministic local parsers, and a fake flaky TMS — **plus** live end-to-end smoke tests against the real TMS sandbox (`https://d2fx6o52qv8n2b.cloudfront.net` using fresh tenant keys created via `POST /v1/sandbox/tenants`). Keep `TEXT_LLM_MODEL`, `TEXT_LLM_API_KEY`, `GEMINI_API_KEY`, `VOICE_LIVE_MODEL`, and INR pricing rates strictly env-configured so the user can swap in their chosen text LLM model and live keys without code changes.
3. **Exact eval hook contract:** Keep `POST /api/eval/conversations` (`{"awb", "tms_api_key"}` → `{"conversation_id", "messages": [{"text"}]}`) and `POST /api/eval/conversations/{id}/messages` (`{"text"}` → `{"messages": [{"text"}]}`) exact, synchronous (including any TMS write-back), and gated solely by `ENABLE_EVAL_HOOKS=true`.
