# Dellivery NDR Rescue

Multilingual AI NDR (Non-Delivery Report) Rescue pilot system for Dellivery COD shipments across **English**, **Hinglish**, **Hindi**, and **Tamil** — combining a resilient idempotent TMS client, strict zero-address-to-LLM agent orchestration, Gemini Live outbound voice fallback, Ops Console + WhatsApp-style customer chat, brand configuration, and a 300-conversation evaluation harness.

---

## Architecture

Deployed as a clean **3-service Docker Compose stack** behind **Dokploy (Traefik)** — no separate Nginx container required. FastAPI serves both the API/WebSockets and the compiled React/Vite SPA directly from `/app/static`.

```text
Internet (HTTPS / WSS)
        │
        ▼
  Dokploy / Traefik  (TLS, Let's Encrypt, WebSockets, X-Forwarded-Proto)
        │
        ▼  internal Docker network (port 8000)
┌──────────────────────────────────────────────────────────┐
│  api (FastAPI + Uvicorn --proxy-headers)                 │
│  • /api/*        REST API, auth, webhooks, /api/eval/*   │
│  • /ws/ops       Ops Console real-time WebSocket hub     │
│  • /ws/voice/*   Gemini Live outbound voice bridge       │
│  • /*            Built React + Vite + Tailwind SPA       │
└──────────────────────┬───────────────────────────────────┘
                       │
          ┌────────────┴────────────┐
          ▼                         ▼
┌─────────────────────┐   ┌───────────────────────────────┐
│  postgres (PG 16)   │◄──┤  worker (python -m app.worker)│
│  • shipments        │   │  • Polls open NDRs            │
│  • conversations    │   │  • Max 1 silence reminder     │
│  • opt_outs         │   │  • Escalates to voice / ops   │
│  • idempotency_     │   │  • Strictly skips is_eval,    │
│    ledger           │   │    opted_out, HUMAN_TAKEOVER  │
│  • rate_limit_      │   └───────────────────────────────┘
│    buckets          │
└─────────────────────┘
```

### Non-Negotiable Safety Guarantees
- **Option A (Strict zero-address-to-LLM):** Customer names, phones, emails, and raw street addresses/landmarks (stored or user-typed) are parsed and masked locally in Python and never sent to any text LLM prompt, Gemini Live instruction, or log.
- **Voice is the exception:** on a call, Google's Gemini Live receives the customer's raw audio, so anything said aloud reaches it. The incoming-call card and the agent's greeting say so, the agent never asks for an address or phone number, and saved transcripts are masked.
- **`tms_key_hash` tenant isolation:** `shipments`, `opt_outs`, `idempotency_ledger`, and `rate_limit_buckets` are all scoped by `sha256(api_key)[:16]`.
- **Idempotent TMS write-backs:** Shared Postgres rate limiter (`TMS_RATE_LIMIT_RPM=28` under the `30 req/min` cap), `Idempotency-Key` on every write, persisted ledger (`PENDING` → `SUCCEEDED` / `UNKNOWN_TIMEOUT`), and reconciliation via `GET /v1/shipments/{awb}`.
- **Re-attempt & address validation:** Dates restricted to `today`..`+3 days` in IST (`Asia/Kolkata`), never Sunday; pincodes must match `^\d{6}$` and pass `GET /v1/pincodes/{pincode}`.
- **Two-turn confirmation** before any `reattempt`, `address_update`, `prepaid`, or `rto` write-back, and **immediate `STOP` opt-out** across `(tms_key_hash, phone_hash)`.

---

## Live Demo & Test Logins

**Live site:** https://ndr.ginux.tech

**No login is needed.** The demo runs with `OPS_LOGIN_REQUIRED=false`, so there is no username or password.

| Page | What to try |
|---|---|
| [`/`](https://ndr.ginux.tech/) | Ops Console: open a conversation, read its audit trail, take over, reply, release. |
| [`/chat`](https://ndr.ginux.tech/chat) | Create a demo failed delivery and chat as the customer. |
| [`/brands`](https://ndr.ginux.tech/brands) | Brand tone, languages and allowed actions. |
| [`/eval`](https://ndr.ginux.tech/eval) | The published evaluation report. |

Because the console is open, anyone with the link can take over chats, write to the TMS sandbox and edit brand rules. Use sandbox data only. To require a login, set `OPS_LOGIN_REQUIRED=true` and `OPS_API_TOKEN`; the token is then the password.

To test through the API, create a TMS key with `POST /v1/sandbox/tenants`, then use the [`/api/eval/*` endpoints](#exact-apieval-contract).

---

## Feature Status

| Feature | Status | Notes |
|---|---|---|
| Chat in English, Hinglish, Hindi and Tamil | ✅ Working | Web chat at `/chat/:id`. |
| Re-attempt, address, prepaid, RTO and `STOP` write-backs | ✅ Working | Customer confirms first, except `STOP`, which applies at once. |
| Idempotent TMS writes, rate limit, retries, reconciliation | ✅ Working | Shared by `api` and `worker` through Postgres. |
| NDR polling, one reminder, then escalation | ✅ Working | Conversation caps apply, so a large backlog waits. |
| Ops Console: queue, takeover, reply, audit trail, metrics | ✅ Working | Includes cost per rescued shipment. |
| Brand rules and evaluation report | ✅ Working | |
| `/api/eval/*` endpoints | ✅ Working | On when `ENABLE_EVAL_HOOKS=true`. |
| Voice call | 🟡 Browser only | Gemini Live rings the customer's open chat page. Tried with few real-microphone calls. |
| TMS webhook | 🟡 Optional | Off by default; polling is the main source. |
| WhatsApp and Telegram | 🟡 Built, off by default | Need provider accounts; see [docs/messaging-setup.md](docs/messaging-setup.md). |
| Calls to a real phone number | ❌ Not built | `PstnSipDialer` is an interface only. |
| RTO rate and re-attempt success | ❌ Not measured | Need delivery outcomes from Dellivery. A "rescue" here means a booked fix, not a delivered parcel. |

**Evaluation:** the published live-model run passed 352 of 352 cases (300 from the pack, 52 of our own) against a fake, flaky TMS, at about ₹0.19 of text-model cost per rescue. We had tuned on those cases by then. The first run on our 52 unseen cases passed 50 and found 3 address leaks, which were then fixed.

---

## AI Usage Log

AI was used heavily to build this project, and it also runs inside the product.

**While building**

| Tool | Used for |
|---|---|
| Claude Code (Claude Opus 5.6 and Sonnet 5.6) | Design spec, plan, code, tests, reviews and docs. Commits it co-wrote carry a `Co-Authored-By: Claude` line. |
| AAS skill packs ([aas-stack.json](aas-stack.json)) | Guidance given to the coding agent for FastAPI, Postgres, Gemini, security, evals and other areas. |

The [design spec](docs/superpowers/specs/2026-12-24-dellivery-ndr-rescue-design.md), [plan](docs/superpowers/plans/2026-12-24-dellivery-ndr-rescue.md) and [agent rules](AGENTS.md) are in the repo.

**Mistakes in the AI-assisted work that testing and review caught**

| Problem | Fix |
|---|---|
| Hindi and Tamil addresses without a pincode reached the model prompt | `aa34aac` |
| The model could say a booking was made when it wasn't | `6d0cffc` |
| A repeated booking could replay an old TMS answer as success | `d2403f7`, `92ef7cf` |
| Voice could book without a clear spoken yes | `cc77c45` |

**Inside the product**

| Model | Used for | Limits |
|---|---|---|
| Text model set by `TEXT_LLM_MODEL` (the published report used `gemini-3.8-flash`) | Understanding customer messages | Contact details and addresses are masked first. Python code checks dates, pincodes and confirmations and makes every TMS write. |
| Gemini Live, set by `VOICE_LIVE_MODEL` | Voice calls | Hears raw call audio; the customer is told. |

---

## Quickstart (Local Docker Compose)

1. **Create `.env` from the template:**
   ```bash
   cp .env.example .env
   ```
   Generate a Fernet key for `DATA_ENCRYPTION_KEY`:
   ```bash
   python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
   ```
   Fill in `DATA_ENCRYPTION_KEY` and (for live LLM/voice turns) `TEXT_LLM_MODEL`, `GEMINI_API_KEY` (or `TEXT_LLM_API_KEY`), and `VOICE_LIVE_MODEL`.

2. **Build and boot the 3-service stack:**
   ```bash
   docker compose up -d --build
   ```
   The `api` container automatically runs `alembic upgrade head` before starting Uvicorn and seeding default brands. The `worker` waits for both `postgres` and `api` to report `healthy`.

3. **Verify:**
   ```bash
   docker compose ps
   curl -sS http://127.0.0.1:8000/api/health
   # Expected: {"status":"ok"}
   curl -sS -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8000/
   # Expected: 200
   curl -sS -w "\nHTTP %{http_code}\n" http://127.0.0.1:8000/api/nonexistent
   # Expected: {"detail":"Not found"} / HTTP 404
   ```

4. **Open in browser:**
   - Ops Console: `http://127.0.0.1:8000/`
   - Customer Chat: `http://127.0.0.1:8000/chat/<conversation_id>`
   - Brand Config: `http://127.0.0.1:8000/brands`
   - Eval Report: `http://127.0.0.1:8000/eval`

---

## Deploying on Dokploy (Recommended Production Path)

A push to `main` is deployed by the `deploy` job in `.github/workflows/ci.yml`, and only after the backend and frontend jobs pass.

Dokploy already manages **Traefik**, automatic **Let's Encrypt HTTPS**, and **WebSocket** upgrades — no Nginx container or custom TLS config is needed.

1. **Create a Compose Service** in Dokploy and point it to this Git repository and branch, with Compose Path set to `docker-compose.yml`.
2. **Avoid host port conflicts (optional):** If another stack on the VPS already binds `5432` or `8000`, remove the `ports:` blocks from `postgres` and `api` in `docker-compose.yml` (both services already declare `expose:` for internal networking and Traefik routing).
3. **Configure Environment Variables** in Dokploy's **Environment** tab (see reference below). In production, set:
   - Strong `POSTGRES_PASSWORD`, `DATA_ENCRYPTION_KEY`, `OPS_API_TOKEN`, `TMS_WEBHOOK_SECRET`
   - `COOKIE_SECURE=true` (also auto-detected from Traefik's `X-Forwarded-Proto: https`)
   - `ENABLE_EVAL_HOOKS=false` (unless actively running external evaluation)
4. **Configure the Domain** in Dokploy's **Domains** tab:
   - Service: `api`
   - Container Port: `8000`
   - HTTPS: enabled (Let's Encrypt)
5. **Deploy** and verify:
   - `https://<your-domain>/api/health` returns `{"status":"ok"}`
   - `https://<your-domain>/` loads the Ops Console SPA
   - `wss://<your-domain>/ws/ops` upgrades cleanly (authenticated via the `HttpOnly` session cookie after login)

---

## Environment Variable Reference

| Variable | Default | Description |
|---|---|---|
| `POSTGRES_USER` / `POSTGRES_PASSWORD` / `POSTGRES_DB` | `dellivery` | PostgreSQL 16 credentials used by `postgres` and default `DATABASE_URL`. |
| `DATABASE_URL` | `postgresql+asyncpg://...@localhost:5432/dellivery` | Async SQLAlchemy connection string for local host runs (`pytest`, eval CLI). |
| `DOCKER_DATABASE_URL` | `postgresql+asyncpg://...@postgres:5432/dellivery` | Optional override for container `DATABASE_URL` (e.g., external managed Postgres on Dokploy). Keeps `.env`'s `@localhost` URL from breaking Compose. |
| `DATA_ENCRYPTION_KEY` | _(required)_ | Fernet key encrypting per-tenant `tms_api_key` at rest. |
| `TMS_BASE_URL` | `https://d2fx6o52qv8n2b.cloudfront.net` | Dellivery TMS API base URL. |
| `TMS_API_KEY` | `""` | Default tenant API key for background polling and webhooks. |
| `TMS_RATE_LIMIT_RPM` | `28` | Shared token-bucket cap (kept below TMS's `30 req/min` limit). |
| `TMS_WEBHOOK_SECRET` | `""` | Expected `X-Webhook-Secret` header for `POST /api/webhooks/tms`. Also the source of the secret callback path (16+ characters needed to register). |
| `TMS_WEBHOOK_PUBLIC_URL` | `""` | Public `https://` origin of this app. When set, the worker subscribes to TMS `ndr.created` events on startup. Empty means polling only. |
| `PUBLIC_BASE_URL` | `""` | Public `https://` origin of this app, used to register the Telegram webhook. |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_BOT_USERNAME` | `""` | Telegram bot. Off while empty. Setup: [docs/messaging-setup.md](docs/messaging-setup.md). |
| `WHATSAPP_*` | `""` | WhatsApp Cloud API. Off while empty. Setup: [docs/messaging-setup.md](docs/messaging-setup.md). |
| `WHATSAPP_RECIPIENTS` | `""` | Numbers we may message first: empty is nobody, a comma-separated list, or `*` for every customer. |
| `TEXT_LLM_MODEL` | `""` | Model-agnostic PydanticAI ID (e.g., `google-gla:gemini-2.5-flash`). |
| `TEXT_LLM_API_KEY` | `""` | Text LLM API key (falls back to `GEMINI_API_KEY`). |
| `LLM_TIMEOUT_SECONDS` | `12` | Time limit for one text LLM call. A failed call is retried once, then the customer gets a safe reply. |
| `LLM_THINKING` | `low` | How long the text model may reason: `minimal`, `low`, `medium`, `high`, or `default` (the provider decides). At the provider default, requests for a Sunday often ran past the time limit. |
| `GEMINI_API_KEY` | `""` | Gemini API key (also powers Gemini Live outbound voice). |
| `VOICE_LIVE_MODEL` | `""` | Gemini Live model ID for outbound voice calls. |
| `VOICE_LIVE_API_VERSION` | `v1beta` | Gemini Live WebSocket API version (`v1beta` or `v1alpha`). |
| `LLM_INPUT_INR_PER_1M` | `0.0` | INR cost rate per 1M input tokens. |
| `LLM_OUTPUT_INR_PER_1M` | `0.0` | INR cost rate per 1M output tokens. |
| `VOICE_MAX_CALL_SECONDS` | `140` | Longest voice call; also caps its cost. |
| `VOICE_INR_PER_MIN` | `0.0` | INR cost rate per minute of voice call. |
| `ENABLE_EVAL_HOOKS` | `false` | Must be `true` to expose `/api/eval/*` (returns `404` when `false`). |
| `REMINDER_AFTER_SECONDS` | `1800` | Silence window before sending the single reminder. |
| `VOICE_AFTER_SECONDS` | `3600` | Silence window after reminder before voice/ops escalation. |
| `POLL_INTERVAL_SECONDS` | `30` | Background worker cycle length. Each cycle reads the newest feed page(s) and part of a full sweep. |
| `POLL_FULL_SWEEP_SECONDS` | `1800` | How often to start a full sweep of the open-NDR feed. |
| `MAX_NEW_CONVERSATIONS_PER_CYCLE` | `10` | New customer conversations the worker may open per cycle, newest failed attempt first. `0` pauses the worker's ingestion. |
| `MAX_OPEN_CONVERSATIONS` | `200` | New conversations stop (polling and webhook) while this many are active. Finished, taken-over, voice-escalated and abandoned ones don't count. |
| `OPS_API_TOKEN` | `""` | Protects Ops/Brand/Metrics/WS routes (`HttpOnly` cookie or `Bearer`). Checked only when `OPS_LOGIN_REQUIRED` is true. |
| `OPS_LOGIN_REQUIRED` | `false` in Compose, `true` in code | `false` opens the Ops Console and its APIs to anyone with the address, including takeover, write-backs and brand rules. Set `true` before using real customer data. |
| `COOKIE_SECURE` | _(auto)_ | Force `Secure` attribute on `ops_session` cookie; otherwise inferred from `X-Forwarded-Proto: https`. |
| `LOG_LEVEL` | `INFO` | Application log level. |

---

## Exact `/api/eval/*` Contract

Gated **solely** by `ENABLE_EVAL_HOOKS=true` (returns `404` when `false`; does **not** require `OPS_API_TOKEN`):

- **Start conversation:**
  ```http
  POST /api/eval/conversations
  Content-Type: application/json

  {"awb": "AWB123456", "tms_api_key": "<tenant-key>"}
  ```
  Response: `{"conversation_id": "<uuid>", "messages": [{"text": "..."}]}`

- **Send customer turn (synchronous, including any TMS write-back):**
  ```http
  POST /api/eval/conversations/{conversation_id}/messages
  Content-Type: application/json

  {"text": "Yes, please confirm"}
  ```
  Response: `{"messages": [{"text": "..."}]}`

---

## G1 300-Conversation Evaluation Harness

Run against the deterministic offline/fake-TMS suite or a live model via environment config:

```bash
uv run --directory backend --python 3.12 python ../eval/run_eval.py \
  --dataset ../1797841775583-dellivery_pack_v1.1/sample_conversations.jsonl \
  --output ../eval/latest_report.json
# Optional flags: --live (real TEXT_LLM_MODEL calls), --flaky (inject TMS faults)
```

Writes `eval/latest_report.json` (gitignored). The Ops Console shows it at `/eval` (`GET /api/eval-report`).

The Docker image ships `eval/published_report.json` instead: totals and case IDs from a live run, made with
`python eval/publish_report.py <live report> eval/published_report.json`. `EVAL_REPORT_PATH` selects the file.

---

## Local Backend Testing & Live TMS Smoke Test

```bash
# Full backend pytest suite (requires Postgres on 127.0.0.1:5432)
uv run --directory backend --python 3.12 pytest -v

# Check frontend TypeScript + production build
npm --prefix frontend run build
```

For a live smoke test against `https://d2fx6o52qv8n2b.cloudfront.net`:
1. Boot the stack with `ENABLE_EVAL_HOOKS=true` in `.env` (for local testing only).
2. Create an ephemeral tenant key via `POST /v1/sandbox/tenants`.
3. Spawn fresh NDRs via `POST /v1/sandbox/ndr` (`CUSTOMER_NOT_REACHABLE`, `ADDRESS_ISSUE`).
4. Drive `POST /api/eval/conversations` and `POST /api/eval/conversations/{id}/messages` (testing `STOP` opt-out and malformed-pincode rejection → valid pincode confirm).
5. Confirm written state directly via `GET /v1/shipments/{awb}` on the real TMS sandbox.

## Documentation

| Doc | Contents |
|---|---|
| [docs/discovery.md](docs/discovery.md) | M1 Discovery Note: users, baseline process, pilot & Week-1 metrics, scope/non-scope, and risks. |
| [ARCHITECTURE.md](ARCHITECTURE.md) | System diagram, module map, conversation state machine, PostgreSQL schema, Option A security model, ADRs, and trade-offs. |
| [docs/api-reference.md](docs/api-reference.md) | Complete REST API & WebSocket protocol reference, auth boundaries, and curl examples. |
| [docs/runbook.md](docs/runbook.md) | Production health checks, log/migration verification, troubleshooting table, rollback SOP, and how to explain a wrong reschedule. |
| [docs/llms.txt](docs/llms.txt) | Compact AI/agent-readable index of documentation and core repository paths. |
