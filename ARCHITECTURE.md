# Architecture Reference — Dellivery NDR Rescue

> Technical architecture guide structured with AAS `docs-architect` and `documentation-templates` practices. Every claim, path, and table reflects the verified repository state.

---

## 1. Executive Summary

Dellivery NDR Rescue automates recovery of failed Cash-on-Delivery (COD) orders across **English**, **Hinglish**, **Hindi (Devanagari)**, and **Tamil script**. It combines:

- Dual NDR ingestion (TMS polling, plus an opt-in webhook)
- A privacy-hardened multilingual conversation orchestrator (Option A zero-address-to-LLM)
- Resilient, rate-limited, idempotent TMS write-backs with post-timeout reconciliation
- A browser-based Gemini Live outbound voice fallback with a clean PSTN adapter boundary
- A real-time React Ops Console, Brand Config UI, WhatsApp-style customer chat, and 300-row G1 evaluation harness

For business context, baseline metrics, and Week-1 rollout targets, see [discovery.md](docs/discovery.md).

### Reading Paths
- **Operators / Evaluators:** Start with [README.md](README.md) → [discovery.md](docs/discovery.md) → [runbook.md](docs/runbook.md).
- **Backend / AI Engineers:** Start with Sections 2–6 below → [api-reference.md](docs/api-reference.md).
- **On-Call / Deployment:** Jump to Section 2 below and [runbook.md](docs/runbook.md).

---

## 2. System Boundaries & Deployment Topology

Deployed as a **3-service Docker Compose stack** behind Dokploy/Traefik (no separate Nginx container). FastAPI serves the REST API, WebSockets, and the compiled Vite SPA from `/app/static`.

```mermaid
flowchart LR
  Buyer["COD Buyer (Browser / Chat)"] -->|HTTPS| Traefik["Dokploy / Traefik TLS"]
  Ops["Ops Agent (Browser)"] -->|HTTPS + WSS| Traefik
  Eval["External Eval Harness"] -->|HTTPS| Traefik
  TMSWebhook["TMS Webhook"] -->|POST /api/webhooks/tms| Traefik

  Traefik --> API["api (FastAPI + Uvicorn :8000)"]
  API -->|asyncpg| PG["postgres (PostgreSQL 16)"]
  Worker["worker (python -m app.worker)"] -->|asyncpg| PG
  API -->|Idempotent HTTP + Token Bucket| TMS["Dellivery TMS Sandbox"]
  Worker -->|Open NDR Polling| TMS
  API -->|Zero-PII Prompt| LLM["Text LLM (PydanticAI)"]
  API -->|Bidi WebSocket v1beta| Live["Gemini Live Voice API"]
```

---

## 3. Core Component Map

| Area | Repository Path | Responsibility |
|---|---|---|
| **App entry & SPA serving** | [backend/app/main.py](backend/app/main.py) | FastAPI lifespan, router mounting, structured request logging, SPA fallback (`/app/static`). |
| **Config & crypto** | [backend/app/core/config.py](backend/app/core/config.py), [crypto.py](backend/app/core/crypto.py), [logging.py](backend/app/core/logging.py) | Env-driven `Settings`, Fernet key encryption, `sha256` tenant/phone hashing, `scrub_pii` log filter. |
| **Database schema & seeds** | [backend/app/models/schema.py](backend/app/models/schema.py), [seed.py](backend/app/models/seed.py), [migrations/](backend/migrations/) | Async SQLAlchemy 2.0 ORM models, Alembic migrations, default D2C brand configs. |
| **TMS integration** | [backend/app/tms/client.py](backend/app/tms/client.py), [rate_limiter.py](backend/app/tms/rate_limiter.py), [writeback.py](backend/app/tms/writeback.py), [schemas.py](backend/app/tms/schemas.py) | Retry/backoff HTTP client, shared Postgres token bucket, `Idempotency-Key` write executor, reconciliation. |
| **Option A guardrails & NLP** | [backend/app/agent/address_parser.py](backend/app/agent/address_parser.py), [validators.py](backend/app/agent/validators.py), [templates.py](backend/app/agent/templates.py) | Local address parser & PII redaction, IST/Sunday date checks, 6-digit pincode format check, humanized 4-language templates. |
| **Agent & orchestrator** | [backend/app/agent/llm_agent.py](backend/app/agent/llm_agent.py), [backend/app/services/orchestrator.py](backend/app/services/orchestrator.py) | Model-agnostic PydanticAI agent, conversation state machine, two-turn confirmation, `STOP` opt-out, cost accounting. |
| **API & WebSockets** | [backend/app/api/](backend/app/api/) | Auth cookies/Bearer, Ops REST API, webhook ingest, UUID-scoped customer chat, `/api/eval/*`, `/ws/ops` hub. |
| **Background worker** | [backend/app/worker.py](backend/app/worker.py) | Open NDR polling, max 1 silence reminder, voice escalation; strictly skips `is_eval`, `opted_out`, `HUMAN_TAKEOVER`. |
| **Messaging channels** | [backend/app/messaging/](backend/app/messaging/), [messaging_routes.py](backend/app/api/messaging_routes.py) | WhatsApp Cloud API and Telegram: signed webhooks, one turn per stored message, at-most-once sending, opt-out check before each send. Off until configured; see [messaging-setup.md](docs/messaging-setup.md). |
| **Voice bridge** | [backend/app/voice/gemini_live.py](backend/app/voice/gemini_live.py), [dialer.py](backend/app/voice/dialer.py) | Gemini Live 16 kHz / 24 kHz WebSocket bridge (`v1beta`/`v1alpha`), multi-turn `receive()` loop, server-side tool guards, PSTN adapter boundary. |
| **Eval harness** | [eval/run_eval.py](eval/run_eval.py) | 300-row accuracy, safety, Option A zero-PII prompt leak, double-write, and INR cost report generator. |
| **Frontend SPA** | [frontend/src/](frontend/src/) | Ops Console (`/`), Brand Rules (`/brands`), Eval Report (`/eval`), Customer Chat & Sandbox Launcher (`/chat`, `/chat/:id`), Waybill Wing D brand mark & favicon suite. |

---

## 4. Conversation State Machine

```mermaid
stateDiagram-v2
  [*] --> OPEN
  OPEN --> AWAITING_REPLY: Opener sent
  AWAITING_REPLY --> AWAITING_CONFIRMATION: Valid outcome proposed
  AWAITING_REPLY --> REMINDER_SENT: Silence >= REMINDER_AFTER_SECONDS (max 1)
  REMINDER_SENT --> AWAITING_CONFIRMATION: Customer replies with outcome
  REMINDER_SENT --> VOICE_ESCALATED: Silence >= VOICE_AFTER_SECONDS
  AWAITING_CONFIRMATION --> RESOLVED: Confirmed (reattempt / address_update / prepaid)
  AWAITING_CONFIRMATION --> RTO_CONFIRMED: Confirmed (rto)
  AWAITING_CONFIRMATION --> AWAITING_REPLY: Customer rejects or changes mind
  AWAITING_REPLY --> HUMAN_TAKEOVER: Ops agent takes over
  AWAITING_CONFIRMATION --> HUMAN_TAKEOVER: Ops agent takes over
  REMINDER_SENT --> HUMAN_TAKEOVER: Ops agent takes over
  VOICE_ESCALATED --> HUMAN_TAKEOVER: Ops agent takes over
  HUMAN_TAKEOVER --> AWAITING_REPLY: Ops releases to AI
  AWAITING_REPLY --> OPTED_OUT: Customer sends STOP
  AWAITING_CONFIRMATION --> OPTED_OUT: Customer sends STOP
  REMINDER_SENT --> OPTED_OUT: Customer sends STOP
  VOICE_ESCALATED --> OPTED_OUT: Customer sends STOP
  AWAITING_REPLY --> CLOSED_POLITE: Abuse / firm refusal
  RESOLVED --> [*]
  RTO_CONFIRMED --> [*]
  OPTED_OUT --> [*]
  CLOSED_POLITE --> [*]
```

---

## 5. Data Model (PostgreSQL 16)

All tables are defined in [backend/app/models/schema.py](backend/app/models/schema.py). Multi-tenant isolation is enforced via `tms_key_hash` (`sha256(api_key)[:16]`).

| Table | Purpose | Key Isolation / Idempotency Scope |
|---|---|---|
| `brand_configs` | Per-brand tone, allowed actions, languages, escalation contact | `brand_name` |
| `shipments` | Ingested NDR shipments, Fernet-encrypted PII & `tms_api_key`, `phone_hash` | `(tms_key_hash, ndr_id)` and `(tms_key_hash, awb)` |
| `conversations` | Active state, language, `pending_action`, timers, token/voice/INR cost totals, `is_eval` | Linked to `shipments.id` |
| `messages` | Inbound/outbound messages storing both `body_masked` and `body_raw` | Linked to `conversations.id` |
| `timeline_events` | Append-only per-shipment audit trail (ingestion, guards, writes, takeovers, voice) | `tms_key_hash`, `awb` |
| `idempotency_ledger` | Write-back state machine (`PENDING` → `SUCCEEDED` / `UNKNOWN_TIMEOUT`) | `tms_key_hash`, `idempotency_key` |
| `opt_outs` | Permanent `STOP` opt-out blocks | `(tms_key_hash, phone_hash)` |
| `channel_links` | The WhatsApp number or Telegram chat of a conversation, encrypted plus a lookup hash | `conversation_id` |
| `message_deliveries` | Send state of each WhatsApp or Telegram message | `message_id` (unique) |
| `inbound_events` | Received messages, stored before they are answered | `(provider, external_id)` |
| `rate_limit_buckets` | Shared Postgres token bucket for `api` + `worker` | `tms_key_hash` |

---

## 6. Security & Privacy Model (Option A)

1. **Strict zero-address-to-LLM:** Customer names, phone numbers, emails, and raw street addresses or landmarks (both stored and user-typed) are extracted and masked locally in Python before any LLM prompt, Gemini Live instruction, WebSocket text frame, or application log is emitted.
   - **Exception, voice calls:** Gemini Live receives the customer's raw audio, so an address spoken aloud does reach Google. We tell the customer on the incoming-call card and in the greeting, never ask for an address or phone number on a call, send new addresses to the chat, and mask saved transcripts.
2. **At-rest encryption:** Per-tenant `tms_api_key` and raw PII fields are encrypted with Fernet (`DATA_ENCRYPTION_KEY`).
3. **Authentication boundaries:**
   - Ops Console, Brand Config, Metrics, Timeline, Demo Spawn, and WebSockets (`/ws/ops`, and `/ws/voice/{id}` without a customer call pass) require `OPS_API_TOKEN` via `HttpOnly` `SameSite=Lax` cookie (`ops_session`) or `Authorization: Bearer <token>` when `OPS_LOGIN_REQUIRED=true`. The public demo runs with it off, so its console is open to anyone with the address; turn it on before using real customer data.
   - A customer can join only their own waiting call: `POST /api/chat/{uuid}/call-pass` sets a 60-second `HttpOnly` `SameSite=Strict` cookie, signed for that conversation and sent only to its `/ws/voice/{uuid}`.
   - Customer chat endpoints (`GET/POST /api/chat/{uuid}*`) are intentionally unauthenticated and scoped strictly to unguessable UUIDs — AWB lookup on `/chat` routes through the authenticated `/api/conversations?q=` endpoint.
   - `/api/eval/*` is gated **solely** by `ENABLE_EVAL_HOOKS=true` (returns `404` when `false`).
4. **Hard policy guards:** Two-turn confirmation before writes, IST `today..+3` and no-Sunday validation, 6-digit + live TMS pincode check, immediate `STOP` opt-out, and no refund/discount/free-delivery promises.
5. **Placeholder phone safety:** Demo spawns generate a unique synthetic phone number so testing `STOP` on one demo never blocks later demos, and the backend guards against blocking placeholder phones (`0000000000`, `9999999999`, or `<8` digits).

---

## 7. Architecture Decision Records (ADRs)

### ADR-001: PostgreSQL 16 over SQLite
- **Context:** Both `api` and `worker` execute concurrent timer transitions, rate-limit refills, and idempotency ledger updates.
- **Decision:** Use PostgreSQL 16 (`asyncpg` + SQLAlchemy 2.0 + Alembic) instead of SQLite WAL.
- **Consequences:** Enables row-level locking (`FOR UPDATE`) for timer/state races and a shared multi-process token bucket (`rate_limit_buckets`), at the cost of running a DB service container.

### ADR-002: Option A (Strict Zero-Address-to-LLM)
- **Context:** COD buyers share street addresses, landmarks, and phone numbers in free-form chat across 4 languages.
- **Decision:** Parse/mask addresses and PII locally in Python and interpolate final confirmations from local templates; never forward raw PII to any text LLM. Voice audio can't be masked before Gemini Live hears it; see section 6.
- **Consequences:** Strongest privacy posture (the published live G1 run found `0` PII leaks in 218 prompt checks; the earlier first run on 52 held-out cases found 3, shown separately on `/eval`); slightly stricter local parser coverage required for unusual Indian address phrasing.

### ADR-003: Idempotency Ledger with Post-Timeout Reconciliation
- **Context:** The TMS sandbox enforces `30 req/min`, injects random `5xx` errors, and drops write responses that actually succeeded.
- **Decision:** Rate-limit globally at `TMS_RATE_LIMIT_RPM=28`, persist `PENDING` before every write with `Idempotency-Key`, and reconcile `UNKNOWN_TIMEOUT` via `GET /v1/shipments/{awb}`.
- **Consequences:** Prevents double reschedules under flaky networks; adds one DB write before external mutations.

### ADR-004: 3-Service Compose behind Dokploy/Traefik (No Separate Nginx)
- **Context:** Production deploys on Dokploy, which already runs Traefik for TLS, Let's Encrypt, and WebSocket upgrades.
- **Decision:** Bundle compiled frontend static assets into the `api` image (`/app/static`) and serve SPA fallback directly from FastAPI, omitting an Nginx container.
- **Consequences:** Simpler stack (`postgres`, `api`, `worker`), zero duplicate reverse-proxy config, and automatic `X-Forwarded-Proto` cookie handling.

### ADR-005: Gemini Live Browser Bridge + PSTN Adapter Boundary
- **Context:** Pilot requires outbound voice escalation for silent buyers without provisioning a live telecom carrier trunk.
- **Decision:** Ship a browser WebSocket Gemini Live bridge (`v1beta` default via `VOICE_LIVE_API_VERSION`) backed by server-side tool execution and a clean `VoiceDialer` boundary (`PstnSipDialer` is the unimplemented PSTN side) in `backend/app/voice/dialer.py`.
- **Consequences:** The customer answers in the browser on their chat page (`/chat/:id`), and ops can place a test call. No phone network is involved; real SIP/PSTN (e.g., Exotel/Twilio) swaps in later without changing agent prompts or safety logic.

---

## 8. Main Trade-offs

| We chose | We gave up | We would change it when |
|---|---|---|
| Web chat first; WhatsApp and Telegram built but off until configured | Reaching customers on their own phone today | A WhatsApp Business account and approved templates are ready. The pilot's RTO target can't be measured without real reach. |
| Voice calls in the browser | Ringing a real phone; the customer must have the chat page open | A telephony account exists. `PstnSipDialer` is only a boundary today. |
| Masking addresses locally with patterns | Some unusual address wordings may be parsed badly or missed | A locally hosted model can parse addresses. |
| Sending raw call audio to Gemini Live | The zero-address rule on calls: anything said aloud reaches Google | Legal objects. Leave `VOICE_LIVE_MODEL` blank to run text only. |
| Polling, with the webhook optional | A slightly faster pickup | Never fully: the TMS team says the webhook drops events. |
| Caps on new and open conversations | Contacting everyone within 30 minutes when there is a backlog | A load test shows higher caps are safe. |
| An open Ops Console on the public demo | Access control on that deployment | Before any real customer data: set `OPS_LOGIN_REQUIRED=true`. |
