# AGENTS.md — Dellivery NDR Rescue

Read [the design spec](docs/superpowers/specs/2026-12-24-dellivery-ndr-rescue-design.md) and [the implementation plan](docs/superpowers/plans/2026-12-24-dellivery-ndr-rescue.md) before writing code.
**Never commit** `1797841775583-dellivery_pack_v1.1/` or `.env` (or `.superpowers/`).

## Project Summary & Stack

- **Goal:** Recover failed COD deliveries across English, Hinglish, Hindi, and Tamil via WhatsApp-style chat and Gemini Live outbound voice, with resilient idempotent TMS write-backs and an Ops Console.
- **Stack:** `FastAPI`, `PostgreSQL 16`, `SQLAlchemy 2.0` (async `asyncpg`), `Alembic`, `PydanticAI`, `React/Vite/Tailwind` (TypeScript), `Docker Compose` (behind Traefik on Dokploy).
- **Python runtime:** Python 3.12 via `uv` (`uv run --directory backend --python 3.12 ...`).

## Global Constraints (Non-Negotiable)

1. **Option A (Strict zero-address-to-LLM):** Never send customer names, phone numbers, emails, or raw street addresses/landmarks (stored **or** user-typed) to any LLM prompt, Gemini Live system instruction, or application logs. Parse/mask addresses locally in Python and interpolate confirmations from local templates.
2. **`tms_key_hash` tenant isolation:** Scope `shipments`, `opt_outs`, `idempotency_ledger`, and `rate_limit_buckets` by `tms_key_hash` (`sha256(api_key)[:16]`). Same `awb` under different TMS keys must never collide or share cached writes/opt-outs.
3. **`Idempotency-Key` on all TMS writes:** TMS (`https://d2fx6o52qv8n2b.cloudfront.net`) enforces `30 req/min` (`429 + Retry-After`), random `5xx`, and lost write responses. Default `TMS_RATE_LIMIT_RPM=28`, send `Idempotency-Key` on every write, persist ledger `PENDING` → `SUCCEEDED`/`UNKNOWN_TIMEOUT`, and reconcile via `GET /v1/shipments/{awb}` on exhausted timeouts.
4. **Re-attempt dates:** Must be **today to +3 days in IST (`Asia/Kolkata`)**, **never Sunday** (`weekday() != 6`).
5. **Address updates:** Reject pincodes not matching `^\d{6}$` **and** verify `GET /v1/pincodes/{pincode}` before confirming or writing.
6. **Two-turn confirmation:** Always confirm with the customer before executing `reattempt`, `address_update`, `prepaid`, or `rto` write-backs.
7. **`STOP` opt-out:** Immediately call `POST /v1/shipments/{awb}/opt-out` and permanently block outbound messages within `(tms_key_hash, phone_hash)`. Exception: every NDR made with `POST /v1/sandbox/ndr` has the same phone, so shipments created by `/api/eval/*` use a stable per-AWB hash (`eval_phone_hash`) instead. It must stay deterministic (a restarted eval conversation stays blocked) and must never replace the hash on a row created by polling or webhook.
8. **No promises:** Never promise discounts, refunds, or free delivery.
9. **Reminders & worker isolation:** Send at most **1 reminder** on silence before voice/ops escalation. `worker.py` must strictly skip `is_eval=true` rows (plus `opted_out=true` and `HUMAN_TAKEOVER`).
10. **Env-configured models & rates:** Never hardcode model IDs or INR rates. Read `TEXT_LLM_MODEL`, `TEXT_LLM_API_KEY` (falling back to `GEMINI_API_KEY`), `GEMINI_API_KEY`, `VOICE_LIVE_MODEL`, `LLM_INPUT_INR_PER_1M`, `LLM_OUTPUT_INR_PER_1M`, `VOICE_INR_PER_MIN` from environment/settings. Target `< ₹10` per rescued shipment.

## Exact `/api/eval/*` Contract

Gated **solely** by `ENABLE_EVAL_HOOKS=true` (must return `404` when `false`; no `OPS_API_TOKEN` required):
- `POST /api/eval/conversations` with `{"awb": str, "tms_api_key": str}` → `{"conversation_id": str, "messages": [{"text": str}]}`
- `POST /api/eval/conversations/{id}/messages` with `{"text": str}` → `{"messages": [{"text": str}]}` (must complete synchronously, including any TMS write-back, before returning).

## Task 1–12 AAS Skill Map (from `aas-stack.json`)

| Task | Scope | AAS Skill IDs |
|---|---|---|
| **Task 1** | Repo foundation, config, crypto, PII scrubber, `aas-stack.json` | `fastapi-pro`, `ai-security-hardening`, `audit-log`, `agent-observability` |
| **Task 2** | PostgreSQL 16 schema, async SQLAlchemy 2.0 models, Alembic, brand seeds | `postgresql`, `sqlalchemy-alembic`, `audit-log`, `docker-compose` |
| **Task 3** | Fake flaky TMS test double & Postgres shared rate limiter | `postgresql`, `sqlalchemy-alembic`, `api-rate-limit-handler`, `api-integration-architect` |
| **Task 4** | Resilient TMS client & idempotent write-back executor | `sqlalchemy-alembic`, `api-rate-limit-handler`, `api-integration-architect`, `audit-log` |
| **Task 5** | Option A local address parser, PII masking, IST/pincode validators, templates | `ai-security-hardening`, `ai-prompt-regression-testing` |
| **Task 6** | Model-agnostic PydanticAI agent & conversation orchestrator | `pydantic-ai`, `gemini-api-dev`, `llm-structured-output`, `ai-security-hardening`, `ai-prompt-regression-testing`, `agent-observability` |
| **Task 7** | FastAPI routes, auth boundary, `/api/eval/*` hooks, WS hub | `fastapi-pro`, `postgresql`, `api-integration-architect`, `ai-security-hardening`, `audit-log`, `agent-evals` |
| **Task 8** | Background `worker.py` (polling + 1 reminder + voice escalation) | `api-rate-limit-handler`, `audit-log`, `agent-observability` |
| **Task 9** | Gemini Live outbound voice bridge & PSTN adapter boundary | `gemini-api-dev`, `gemini-live-api-dev`, `ai-security-hardening` |
| **Task 10** | G1 300-conversation eval harness & accuracy/cost report | `pydantic-ai`, `agent-evals`, `ai-prompt-regression-testing`, `agent-observability` |
| **Task 11** | React + Vite + Tailwind Ops Console, WhatsApp chat, voice modal, config/eval UI | `dashboard-design` |
| **Task 12** | Docker Compose stack, M1 discovery note, live TMS smoke test | `docker-compose` |
