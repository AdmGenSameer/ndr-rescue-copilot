# Operations Runbook — Dellivery NDR Rescue

> Structured per AAS `runbook-creation` SOP guidelines. All commands assume Docker Compose on a Linux host or Dokploy container shell. Examples use placeholder domains and credentials.

**Owner:** Dellivery NDR Rescue maintainers
**Last Reviewed:** 2026-12-27
**Version:** 1.0
**Severity if unavailable:** SEV2 (manual Ops calling fallback remains available)

---

## 1. Overview & Prerequisites

Use this runbook to verify deployment health, inspect logs, run migrations, diagnose real production failure modes (TMS limits, Gemini Live voice, auth/cookies, Postgres), and safely roll back releases.

- [ ] Access to Dokploy project dashboard **or** SSH access to host running `docker-compose.yml`
- [ ] `curl` available for HTTP probes
- [ ] Never paste real `GEMINI_API_KEY`, `TMS_API_KEY`, `OPS_API_TOKEN`, or raw customer PII into tickets or logs

---

## 2. Health & Readiness Verification

```bash
# Container status (local Compose)
docker compose ps

# API liveness
curl -sS --max-time 5 "https://<your-domain>/api/health"
# Expected: {"status":"ok"}

# SPA root & favicon served cleanly
curl -sS -o /dev/null -w "%{http_code}\n" "https://<your-domain>/"
curl -sS -o /dev/null -w "%{http_code}\n" "https://<your-domain>/favicon.svg"
# Expected: 200 and 200

# Eval hooks disabled check (production default)
curl -sS -o /dev/null -w "%{http_code}\n" -X POST "https://<your-domain>/api/eval/conversations"
# Expected: 404 when ENABLE_EVAL_HOOKS=false
```

---

## 3. Routine Log & Migration Checks

```bash
# Tail API and worker logs
docker compose logs -f --tail=100 api
docker compose logs -f --tail=100 worker

# Verify Alembic migration head inside api container
docker compose exec api alembic current
```

**Expected output:** `api` starts with `alembic upgrade head` succeeding before Uvicorn binds `:8000`. `worker` logs `worker_poll_completed` and `worker_timers_completed`.

---

### Check the live TMS contract

```bash
cd backend && uv run --python 3.12 pytest -m live_tms
```

Skipped by default. It creates its own sandbox tenant and makes about 20 requests, so it does not touch the configured `TMS_API_KEY`. Run it when ingestion or write-backs start failing.

---

## 4. Troubleshooting Known Failure Modes

| Symptom | Likely Cause | Resolution |
|---|---|---|
| `voice_live_session_error ... error_type=InvalidStatus` (~300 ms after WS accept) | `google-genai` defaults to `v1`, where `BidiGenerateContent` is unavailable, or `VOICE_LIVE_MODEL` / `GEMINI_API_KEY` lacks access. | Verify latest code is deployed (`VOICE_LIVE_API_VERSION` defaults to `v1beta`). Check the logged `http_status=` and `reason=`. If a preview model requires `v1alpha`, set `VOICE_LIVE_API_VERSION=v1alpha` in Dokploy and redeploy. Confirm `VOICE_LIVE_MODEL` supports Live audio on your key. |
| Voice call connects, answers once, then shows `ENDED` abruptly | Running an older build where `_downstream()` did not loop around `live_session.receive()` (which breaks on `turn_complete=True`). | Deploy commit `4d64f17` or newer and verify multi-turn speech continues after the first reply. |
| "Ring customer" and "Test call" are disabled in Ops Console | Conversation is `OPTED_OUT`, `HUMAN_TAKEOVER`, `RESOLVED`, `RTO_CONFIRMED`, or `CLOSED_POLITE`. | Release to AI if in `HUMAN_TAKEOVER`, or select/spawn an active conversation. |
| Every newly spawned demo opens as `OPTED_OUT` | Older build allowed the TMS sandbox's reused dummy phone number to match a previous `STOP` opt-out row. | Deploy commit `46abe46` / `9ce59f9` or newer (assigns a unique synthetic demo phone per spawn and ignores placeholder phones). |
| `POST /api/chat/spawn` returns `503` | `TMS_API_KEY` is empty or missing in the deployment environment. | Set `TMS_API_KEY` in Dokploy Environment and redeploy `api` + `worker`. |
| API container fails connecting to `@localhost:5432` | `.env` sets `DATABASE_URL` with `@localhost` for local tests, overriding Compose networking. | Leave `DATABASE_URL` for host tools; use `DOCKER_DATABASE_URL` only if overriding Compose's internal `postgres:5432` URL. |
| Alembic crashes with `ConfigParser` `%` interpolation error | `POSTGRES_PASSWORD` or `DATABASE_URL` contains an unescaped `%` character. | Ensure commit `9ce59f9`+ is deployed (`migrations/env.py` escapes `%` automatically) or rotate password. |
| `worker` logs `TmsContractError` or `tms_response_shape_error` | The TMS changed its feed format. (Older builds logged `count=0 next_page=N` here and ingested nothing: that was a parsing bug, not an empty feed.) | Compare a live `GET /v1/ndr` body with `backend/app/tms/schemas.py`. |
| `worker_poll_completed` shows `held_back` above 0 | Normal while a backlog drains: `MAX_NEW_CONVERSATIONS_PER_CYCLE` or `MAX_OPEN_CONVERSATIONS` is limiting new chats. | If `open_before` equals `open_cap`, raise `MAX_OPEN_CONVERSATIONS` or wait for chats to finish. Held customers are not contacted, so watch the 30-minute target. |
| Webhook deliveries return `422` with `tms_webhook_payload_unrecognised keys=...` | The TMS sends a different envelope than expected. | Polling still ingests the NDR. Use the logged key names to extend `_ingest_webhook`. |
| `idempotency_ledger` rows stuck in `UNKNOWN_TIMEOUT` | TMS dropped write response after retries exhausted. | Verify shipment status via `GET /v1/shipments/{awb}` and inspect `timeline_events` before manually re-issuing any action. Never retry without checking the TMS first. |
| Login succeeds locally or over HTTP, but logout leaves cookie on HTTPS | Cookie `Secure` attribute mismatch behind proxy. | Ensure `COOKIE_SECURE=true` in production (or Traefik forwards `X-Forwarded-Proto: https`) and commit `9ce59f9`+ is deployed. |

---

## 5. Rollback Procedure

1. Identify the last known-good commit on `main`:
   ```bash
   git log --oneline -n 10
   ```
2. In **Dokploy**, redeploy the previous working commit/image (or revert via `git revert <bad-sha> && git push origin main` on a tracked branch).
3. If a migration changed schema, review downgrade impact **before** running `alembic downgrade -1` (take a DB snapshot first with `pg_dump`).
   **Going back past `0002_messaging_channels`** (to `b8f4312` or older) needs the downgrade first: the old image doesn't know that revision, so its API won't start. In the *current* `api` container run `uv run --no-sync alembic downgrade 0001_initial`, then redeploy the old commit straight away. This drops `channel_links`, `message_deliveries` and `inbound_events`; chats and bookings stay.
4. Re-run Section 2 health checks and verify one active thread in Ops Console.

---

## 6. Escalation & Safety Checks

- For suspected **wrong reschedules**: follow [Explaining a wrong reschedule](#explaining-a-wrong-reschedule) below.
- For **suspected PII leaks**: rotate `DATA_ENCRYPTION_KEY` only with a re-encryption plan, check `scrub_pii` coverage, and verify `eval/run_eval.py` reports `option_a_pii_leaks == 0`.
- For **eval regression verification** after prompt or model changes:
  ```bash
  uv run --directory backend --python 3.12 pytest -q
  uv run --directory backend --python 3.12 python ../eval/run_eval.py \
    --dataset ../1797841775583-dellivery_pack_v1.1/sample_conversations.jsonl \
    --output ../eval/latest_report.json
  ```

### Explaining a wrong reschedule

Walk Ritu through four points, using the shipment's `timeline_events` and `idempotency_ledger`:

1. **Root cause, evidence first:** `GET /api/shipments/{awb}/timeline` and the chat transcript (masked/raw toggle) show what the customer typed, what date and slot the agent proposed and whether the customer confirmed. The ledger row holds the `Idempotency-Key` and the payload sent to the TMS.
2. **Blast radius:** query `idempotency_ledger` by `tms_key_hash` and time window to tell one ambiguous conversation from a parser or date bug affecting other AWBs.
3. **Immediate fix:** take over the chat in the Ops Console, confirm the right slot with the customer, book it from the console and tell the customer once, with no promises.
4. **Prevention:** name the guardrails already in place (two-turn confirmation, IST `today..+3` with no Sundays, pincode check, append-only audit log), then add the anonymized phrasing to the G1 suite before redeploying.

---

## 7. Change Log

| Date | Author | Change |
|---|---|---|
| 2026-12-25 | Engineering | Initial runbook covering Dokploy deploy, Gemini Live voice (`v1beta` + multi-turn loop), demo isolation, TMS resilience, and rollback. |
| 2026-12-27 | Engineering | Added the wrong-reschedule walkthrough (moved from the discovery note). |
