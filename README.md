# Dellivery NDR Rescue

Multilingual AI NDR (Non-Delivery Report) Rescue pilot system for Dellivery COD shipments — featuring a resilient TMS client, strict zero-address-to-LLM agent orchestration, idempotent TMS write-backs, Gemini Live outbound voice fallback, Ops Console + WhatsApp-style customer chat, and a 300-conversation evaluation harness.

> _Full architecture, quickstart, deployment guide, and live TMS sandbox instructions will be completed in Task 12._

## Stack

- **Backend:** Python 3.12 (`uv`), FastAPI, SQLAlchemy 2.0 (async `asyncpg`), Alembic, PostgreSQL 16, PydanticAI, `google-genai`, `httpx`
- **Frontend:** React, Vite, TypeScript, Tailwind CSS, `lucide-react`
- **Deployment:** Nginx + Docker Compose
