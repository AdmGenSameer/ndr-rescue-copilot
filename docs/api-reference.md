# API & WebSocket Reference — Dellivery NDR Rescue

> Structured per AAS `api-documentation` and `documentation-templates` guidelines. All routes are verified directly against `backend/app/`. Placeholder tokens/keys are used in examples — never commit real credentials.

---

## 1. Authentication & Access Boundaries

| Boundary | Mechanism | Applies To |
|---|---|---|
| **Ops Auth** | `Authorization: Bearer <OPS_API_TOKEN>` **or** `HttpOnly` `ops_session` cookie (from `POST /api/auth/login`). Open to everyone when `OPS_LOGIN_REQUIRED=false` (the Compose default, used by the public demo) or `OPS_API_TOKEN` is unset. | Ops Console, Brands, Metrics, Timeline, Eval Report, Demo Spawn, `/ws/ops`, `/ws/voice/{id}` |
| **Customer Chat** | Unauthenticated, scoped solely to unguessable conversation UUID. | `GET /api/chat/{id}`, `POST /api/chat/{id}/messages` |
| **Eval Hooks** | Gated **solely** by `ENABLE_EVAL_HOOKS=true` (returns `404` when `false`; no Ops token required). | `/api/eval/*` |
| **TMS Webhook** | Optional `X-Webhook-Secret` header matched with constant-time compare when `TMS_WEBHOOK_SECRET` is set. | `POST /api/webhooks/tms` |

---

## 2. Health & Authentication

### `GET /api/health`
Public liveness probe used by Docker health checks and Traefik.
- **Response `200`:** `{"status": "ok"}`

### `GET /api/auth/session`
Tells the console whether it has a login. Public.
- **Response `200`:** `{"login_required": false}`

### `POST /api/auth/login`
Validates `OPS_API_TOKEN` and sets an `HttpOnly`, `SameSite=Lax` cookie (`Secure` inferred from `X-Forwarded-Proto: https` or `COOKIE_SECURE`).
- **Body:** `{"token": "<OPS_API_TOKEN>"}`
- **Response `200`:** `{"ok": true}`
- **Errors:** `401 Invalid token`

### `POST /api/auth/logout`
Clears the `ops_session` cookie (matching the `Secure` attribute).
- **Response `200`:** `{"ok": true}`

---

## 3. Exact `/api/eval/*` Contract

Gated solely by `ENABLE_EVAL_HOOKS=true`. Both endpoints run synchronously (including any TMS write-back) before returning.

### `POST /api/eval/conversations`
Starts an isolated eval conversation (`is_eval=true`) for `(tms_key_hash, awb)` by reading the shipment/NDR from the TMS sandbox with the supplied tenant key.

- **Body:**
  ```json
  { "awb": "AWB123456", "tms_api_key": "<tenant-key>" }
  ```
- **Response `200`:**
  ```json
  {
    "conversation_id": "550e8400-e29b-41d4-a716-446655440000",
    "messages": [{ "text": "..." }]
  }
  ```
- **Errors:** `404` (hooks disabled or shipment not found), `400` (empty fields), `401` (TMS auth failed), `502` (upstream TMS error), `503` (missing `DATA_ENCRYPTION_KEY`).

### `POST /api/eval/conversations/{conversation_id}/messages`
Delivers one customer message and returns the agent's replies once all processing and TMS write-backs complete.

- **Body:**
  ```json
  { "text": "Yes, please confirm" }
  ```
- **Response `200`:**
  ```json
  { "messages": [{ "text": "..." }] }
  ```

---

## 4. Customer Chat Endpoints (`/api/chat`)

### `POST /api/chat/spawn` *(Ops auth required)*
Creates a fresh NDR on the live TMS sandbox using `TMS_API_KEY`, assigns a unique synthetic phone number so `STOP` tests never block subsequent demos, ingests it, and opens a chat.
- **Body (all optional):** `{"brand_name": "...", "reason_code": "...", "language": "en|hi|hinglish|ta", "customer_name": "...", "city": "...", "pincode": "...", "cod_amount": "..."}`
- **Response `200`:** `{"conversation_id": "<uuid>", "awb": "...", "state": "...", "messages": [{"text": "..."}]}`
- **Errors:** `401` (Ops auth), `502` (TMS error), `503` (`TMS_API_KEY` not configured).

### `GET /api/chat/{conversation_id}` *(Public, UUID-scoped)*
Returns customer-facing chat metadata and message history (no raw PII or ops-internal logs).

### `POST /api/chat/{conversation_id}/messages` *(Public, UUID-scoped)*
- **Body:** `{"text": "<customer message>"}` (`1..4000` chars)
- **Response `200`:** Updated state, language, `opted_out`, and agent reply messages.

---

## 5. Ops Console, Brands, Metrics & Reports *(Ops auth required)*

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/api/conversations` | Filterable queue. Query params: `state`, `reason_code`, `language`, `brand`, `channel`, `q` (matches AWB case-insensitively), `include_eval`, `attention` (only chats that need a person), `limit`, `offset`. Each row lists its `attention_reasons`; `attention_total` counts them under the same filters. |
| `GET` | `/api/conversations/{id}` | Full thread detail including masked/raw messages, shipment summary, `pending_action`, cost totals, and timeline events. |
| `POST` | `/api/conversations/{id}/takeover` | Transitions active thread to `HUMAN_TAKEOVER` and disarms silence timers. Optional body: `{"actor": "ops"}`. |
| `POST` | `/api/conversations/{id}/release` | Returns a `HUMAN_TAKEOVER` thread to the AI; a booked chat goes back to its booked state. `409` if opted out. |
| `POST` | `/api/conversations/{id}/reply` | Sends a manual Ops reply (`{"text": "..."}`) and appends to thread/timeline. |
| `POST` | `/api/conversations/{id}/writeback` | Manual TMS write during `HUMAN_TAKEOVER`: `action` (`reattempt`, `address_update`, `prepaid`, `rto`) with its fields (`date`, `slot`, `note`; `line1`, `landmark`, `city`, `pincode`; `reason`). Same brand, date and pincode rules as the agent. A new pincode needs its `city` (`422` without it), because the TMS otherwise keeps the old one. After a return, only a re-attempt with `override_return: true`. |
| `POST` | `/api/conversations/{id}/retry-write` | Checks the TMS, then retries an unknown write with the same `Idempotency-Key` (optional `idempotency_key`). Needs `HUMAN_TAKEOVER` or an opted-out chat; an unknown `STOP` opt-out write can be retried from any state. |
| `POST` | `/api/conversations/{id}/voice-escalate` | Marks an eligible active thread as `VOICE_ESCALATED` for launching Gemini Live voice. |
| `GET` | `/api/shipments/{awb}/timeline` | Tenant-scoped append-only event timeline for the shipment. |
| `GET` | `/api/brands` | Lists all `brand_configs`. |
| `GET` | `/api/brands/{brand_name}` | Fetches one brand's config. |
| `PUT` | `/api/brands/{brand_name}` | Updates `tone`, `allowed_actions` (`reattempt`, `address_update`, `prepaid`, `rto`), `languages` (`en`, `hi`, `hinglish`, `ta`), and `escalation_contact`. |
| `GET` | `/api/metrics` | Recovery KPIs (`contacted`, `resolved`, `rescued_pct`, `rescued_count`, `rto_confirmed`, `opted_out`, `median_time_to_resolve_seconds`, `avg_cost_inr_per_rescue`). Accepts `include_eval`. |
| `GET` | `/api/eval-report` | Returns the report at `EVAL_REPORT_PATH` (the image sets `eval/published_report.json`; the default is `eval/latest_report.json`), or `404` when absent. |

---

## 6. TMS Webhook

### `POST /api/webhooks/tms`
Ingests an NDR event payload validated against `TmsNdrEvent`. Deduplicates idempotently on `(tms_key_hash, ndr_id)`. Validates `X-Webhook-Secret` if `TMS_WEBHOOK_SECRET` is configured. While `MAX_OPEN_CONVERSATIONS` is reached it stores nothing and returns `{"ok": true, "deduped": false, "held": true, "awb": ...}`; polling picks the NDR up later.

### `GET` and `POST /api/webhooks/whatsapp`
`GET` answers Meta's verification request. `POST` takes messages and delivery reports signed with the app secret (`X-Hub-Signature-256`); a wrong signature returns `401`. Messages are stored, acknowledged with `200` and answered afterwards. `404` while WhatsApp is not configured.

### `POST /api/webhooks/telegram`
Takes bot updates carrying the `X-Telegram-Bot-Api-Secret-Token` the worker registered; otherwise `401`. `404` while Telegram is not configured.

### `POST /api/webhooks/tms/{token}`
The URL the worker registers with the TMS when `TMS_WEBHOOK_PUBLIC_URL` is set. `POST /v1/webhooks` accepts only `{"url"}`, so the TMS cannot be told to send a secret header. The path is the credential instead: `token` is an HMAC-SHA256 derived from `TMS_WEBHOOK_SECRET`. A wrong token, or no configured secret, returns `404`. The token is redacted from application logs and Uvicorn's access log is off; check that your proxy does not keep request paths.

---

## 7. WebSocket Protocols

### `WS /ws/ops` *(Ops auth required via cookie or `Authorization` header)*
Broadcasts real-time JSON events to connected Ops Console tabs:
- `conversation_created`
- `conversation_updated` (new messages and state changes; some carry an `action`, such as `takeover` or `release`)
- `voice_call_started` / `voice_call_ended`

### `WS /ws/voice/{conversation_id}` *(Ops auth, or the customer's call pass)*
`GET /api/chat/{id}` returns `call_waiting: true` while a call is ringing. `POST /api/chat/{id}/call-pass` (no login; `409` if no call is waiting) then sets a 60-second cookie that opens only this socket. One call per conversation at a time, at most `VOICE_MAX_CALL_SECONDS` long. Customers don't receive `tool` frames.

Bidirectional Gemini Live bridge (`16 kHz` PCM mono in, `24 kHz` PCM mono out) using `VOICE_LIVE_API_VERSION` (default `v1beta`):
- **Client → Server:**
  - Binary frames: raw 16-bit LE PCM (`audio/pcm;rate=16000`).
  - JSON text frames: `{"type": "text", "text": "..."}` (scrubbed locally before sending) or `{"type": "hangup"}`.
- **Server → Client:**
  - Binary frames: raw 16-bit LE PCM (`24 kHz`).
  - JSON frames:
    - `{"type": "status", "status": "connecting" | "connected" | "interrupted" | "go_away" | "opt_out" | "time_limit", "sample_rate_in": 16000, "sample_rate_out": 24000}`
    - `{"type": "transcript", "role": "customer" | "agent", "text": "..."}` (masked)
    - `{"type": "tool", "name": "check_pincode" | "propose_outcome" | "confirm_and_write_tms" | "opt_out_customer", "result": {...}}`
    - `{"type": "error", "code": "voice_session_error", "message": "..."}` (includes scrubbed HTTP status if handshake fails)

---

## 8. Quick `curl` Smoke Examples

```bash
BASE="http://127.0.0.1:8000"

# Health check
curl -sS "$BASE/api/health"

# Eval flow (requires ENABLE_EVAL_HOOKS=true)
curl -sS -X POST "$BASE/api/eval/conversations" \
  -H "Content-Type: application/json" \
  -d '{"awb":"<AWB>","tms_api_key":"<SANDBOX_KEY>"}'

curl -sS -X POST "$BASE/api/eval/conversations/<CONVERSATION_ID>/messages" \
  -H "Content-Type: application/json" \
  -d '{"text":"Tomorrow morning please"}'
```
