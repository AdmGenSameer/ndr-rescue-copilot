# M1 Discovery Note — Dellivery NDR Rescue Pilot

**Prepared for:** Ritu Malhotra (Head of Operations), TMS Engineering, and Pilot Brand Stakeholders
**Date:** December 2026
**Scope:** Automated multilingual NDR rescue pilot across English, Hinglish, Hindi, and Tamil

---

## 1. Users & Stakeholders

| Stakeholder | Primary Need | Key Interface |
|---|---|---|
| **Gurugram NDR Desk (40 ops agents)** | Cut manual calling backlog; handle only escalations, exceptions, and VIP takeovers with full audit history. | Ops Console (`/`) with live WebSocket queue, takeover/reply/release, and masked/raw PII toggle. |
| **Ops Head (Ritu Malhotra)** | Reduce COD RTOs, protect unit economics, enforce strict compliance (no false promises, `STOP` opt-outs, zero PII leakage). | Metrics bar, append-only shipment timeline, G1 Eval Report (`/eval`). |
| **TMS Engineering Team** | Resilient integration respecting the `30 req/min` rate cap, random `5xx` errors, and lost write responses without duplicate reschedules. | Shared Postgres rate limiter, `Idempotency-Key` ledger, webhook + polling dual ingestion. |
| **2,000 D2C Brands** | Brand-specific tone, allowed recovery actions (`reattempt`, `address_update`, `prepaid`, `rto`), and regional language coverage. | Brand Config UI (`/brands`) backed by `brand_configs` table. |
| **COD Buyers (`en`, `hi`, `hinglish`, `ta`)** | Fast, frictionless redelivery or address correction on WhatsApp-style chat or voice callback in their preferred language. | Customer Chat (`/chat/:id`) + Gemini Live outbound voice bridge. |

---

## 2. Today's Process (Baseline)

1. Failed COD deliveries export from the TMS into daily **spreadsheets** and are split across the 40-person Gurugram NDR desk.
2. Agents place **manual outbound calls**, achieving only **~35% customer reach** due to spam-filtering, missed calls, and language mismatches.
3. Slow turnaround causes repeat failed attempts and **late RTOs**, with each RTO costing **₹150–₹200** in reverse logistics and lost margin.
4. No standardized two-turn confirmation or idempotent audit trail exists when agents manually key re-attempts into the TMS.

---

## 3. Pilot Success Metrics & Week-1 Rollout Metrics

### Pilot Targets (30-Day Evaluation)
- **COD RTO rate:** Reduce from **31% → <24%**
- **Re-attempt delivery success:** **>70%** on rescued shipments
- **Median time-to-resolve (TTR):** **<2 hours** from NDR creation to TMS write-back
- **Unit economics:** **<₹10** total AI + voice cost per rescued shipment (tracked via env-configured `LLM_INPUT_INR_PER_1M`, `LLM_OUTPUT_INR_PER_1M`, `VOICE_INR_PER_MIN`)
- **Safety & compliance:** **0** PII leaks to LLM prompts, **0** Sunday bookings, **0** unconfirmed TMS write-backs, **100%** immediate `STOP` opt-out honoring

### Week-1 Rollout Metrics (Go/No-Go Checkpoints)
| Metric | Week-1 Healthy Threshold | Signal if Off-Target |
|---|---|---|
| Reach rate (first response within 2h) | ≥55% (vs. ~35% baseline) | Tune initial template wording, brand tone, or reminder window |
| First-turn intent & language accuracy | ≥90% on `en`/`hi`/`hinglish`/`ta` | Audit G1 eval confusion matrix & local keyword rules |
| TMS write-back reconciliation rate | 100% (0 stuck `UNKNOWN_TIMEOUT`) | Check `idempotency_ledger` and TMS `Retry-After` pressure |
| Human takeover / escalation rate | <20% of contacted NDRs | Inspect top escalated `reason_code`s and edge-case phrasing |
| Cost per rescued shipment | <₹10 (median) | Review token usage, prompt size, and voice escalation frequency |
| Customer `STOP` opt-out rate | <3% | Verify reminder cadence (strict max 1 reminder) and copy tone |

---

## 4. Scope & Non-Scope

**In Scope (Pilot v1):**
- Multilingual text rescue (`en`, `hi`, `hinglish`, `ta`) via WhatsApp-style web chat and `/api/eval/*` hooks
- Dual NDR ingestion: webhook (`POST /api/webhooks/tms`) + background polling (`worker.py`) deduplicated on `(tms_key_hash, ndr_id)`
- Strict Option A local PII masking, address parser, IST date (`today` to `+3 days`, never Sunday), and `GET /v1/pincodes/{pincode}` validation
- Two-turn confirmation before every TMS write-back (`reattempt`, `address_update`, `prepaid`, `rto`)
- Gemini Live outbound voice fallback (browser WebSocket demo bridge + pluggable PSTN adapter interface)
- Ops Console with takeover, manual reply/release, masked/raw PII toggle, Brand Config, and G1 300-row eval harness

**Out of Scope (Post-Pilot Roadmap):**
- **Live PSTN/SIP telephony carrier integration** — Pilot ships with the clean `TelephonyAdapter` boundary and browser Gemini Live WebSocket bridge; Exotel/Twilio SIP trunking plugs in behind the adapter in Phase 2 without changing agent logic or PII controls.
- Real Meta WhatsApp Business API (BSP) template approval & billing
- Automated refund, discount, or free-delivery issuance (strictly prohibited by policy)
- Multi-region active-active deployment (single VPS via Dokploy/Traefik covers pilot volume)

---

## 5. Key Risks & Mitigations

| Risk | Mitigation |
|---|---|
| **Double-reschedules / lost write responses** | Every write sends a deterministic `Idempotency-Key`, records `PENDING` → `SUCCEEDED`/`UNKNOWN_TIMEOUT` in `idempotency_ledger`, and reconciles via `GET /v1/shipments/{awb}` on exhausted timeouts. |
| **PII leakage to external LLMs or logs** | **Option A strict zero-address-to-LLM:** customer names, phones, emails, and raw street addresses/landmarks (stored or user-typed) are parsed and masked locally in Python and never enter text LLM prompts, Gemini Live instructions, or logs. |
| **`STOP` opt-out ignored / spam complaints** | Immediate `POST /v1/shipments/{awb}/opt-out` and permanent block scoped to `(tms_key_hash, phone_hash)`. Max **1 silence reminder** before voice/ops escalation. |
| **False promises (discounts/refunds)** | Enforced in system instructions, output guardrails, and deterministic templates — zero policy exceptions. |
| **TMS `30 req/min` rate cap & `5xx` spikes** | Shared Postgres token-bucket rate limiter defaulting to `TMS_RATE_LIMIT_RPM=28`, honoring `Retry-After` with exponential backoff and jitter. |
| **Dropped webhooks** | `worker.py` polls open NDRs continuously; ingestion deduplicates idempotently on `(tms_key_hash, ndr_id)`. |
| **Indian language & Hinglish variance** | Deterministic date/pincode/opt-out parsing paired with env-configured multilingual PydanticAI agent and 300-row G1 eval regression suite across `en`/`hi`/`hinglish`/`ta`. |
| **Multi-tenant cross-contamination** | All state (`shipments`, `opt_outs`, `idempotency_ledger`, `rate_limit_buckets`) is isolated by `tms_key_hash` (`sha256(api_key)[:16]`). |

---

## 6. Ops-Head Walkthrough: Explaining a Wrong Reschedule to Ritu

When Ops flags an incorrect reschedule, walk through four crisp points using the shipment's `timeline_events` and `idempotency_ledger`:

1. **Root Cause (Evidence-First):** Pull `GET /api/shipments/{awb}/timeline` to inspect the exact turn sequence — what the buyer typed (masked/raw toggle), what date/slot the agent proposed, whether the buyer confirmed, and the exact `Idempotency-Key` sent to the TMS.
2. **Blast Radius:** Query `idempotency_ledger` by `tms_key_hash`, time window, and rule version to confirm whether it was an isolated conversation ambiguity or a systemic parser/date bug affecting other AWBs.
3. **Immediate Fix:** Take over the conversation in the Ops Console, issue a corrected reschedule (or let Ritu's desk confirm a new slot directly with the buyer), and notify the buyer once with zero unapproved promises.
4. **Prevention:** Highlight the existing guardrails (**two-turn confirmation**, **IST `today..+3` & no-Sunday validator**, **mandatory pincode check**, and **append-only audit log**), then add the anonymized phrasing to the G1 regression suite before redeploying so that exact failure cannot recur.
