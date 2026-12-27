"""Ops authentication boundary, cookie/bearer checks, and shared request helpers."""

from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
import hashlib
import hmac
import os
import secrets
import time
from typing import Any
from uuid import UUID

from fastapi import APIRouter, FastAPI, HTTPException, Request, Response, WebSocket, status
from pydantic import BaseModel, Field

from app.core.config import Settings, get_settings
from app.services.orchestrator import Orchestrator
from app.tms.client import TmsClient

OPS_COOKIE_NAME = "ops_session"
_SESSION_COOKIE_DOMAIN_TAG = b"dellivery-ops-session-v1"
CALL_PASS_COOKIE_NAME = "call_pass"
CALL_PASS_SECONDS = 60
_CALL_PASS_DOMAIN_TAG = "dellivery-call-pass-v1"

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginRequest(BaseModel):
    """Payload for POST /api/auth/login."""

    token: str = Field(min_length=1, max_length=512)


def get_app_settings(request: Request | WebSocket) -> Settings:
    """Return app-scoped settings (supporting create_app overrides)."""
    settings = getattr(request.app.state, "settings", None)
    if settings is not None:
        return settings
    return get_settings()


def get_orchestrator(request: Request) -> Orchestrator:
    """Return app-scoped conversation orchestrator."""
    orchestrator = getattr(request.app.state, "orchestrator", None)
    if orchestrator is not None:
        return orchestrator
    return Orchestrator(get_app_settings(request))


def get_ws_manager(request: Request | WebSocket) -> Any:
    """Return app-scoped WebSocket connection manager."""
    return getattr(request.app.state, "ws_manager", None)


def parse_uuid_or_404(raw_id: str, label: str = "Resource") -> UUID:
    """Parse a UUID path parameter or raise HTTP 404."""
    try:
        return UUID(raw_id)
    except (ValueError, TypeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"{label} not found",
        ) from exc


def open_tms_client(request: Request, api_key: str) -> AbstractAsyncContextManager[TmsClient]:
    """Build and cleanly close a tenant-scoped TmsClient for one request."""
    return open_tms_client_for_app(request.app, api_key)


@asynccontextmanager
async def open_tms_client_for_app(app: FastAPI, api_key: str) -> AsyncIterator[TmsClient]:
    """The same client for work that runs outside a request."""
    settings = getattr(app.state, "settings", None) or get_settings()
    factory = getattr(app.state, "tms_client_factory", None)
    if factory is not None:
        client = factory(api_key)
    else:
        rate_limiter = app.state.rate_limiter
        client = TmsClient(
            base_url=settings.TMS_BASE_URL,
            api_key=api_key,
            rate_limiter=rate_limiter,
        )
    try:
        yield client
    finally:
        aclose = getattr(client, "aclose", None)
        if callable(aclose):
            await aclose()


def _derive_session_cookie(ops_token: str) -> str:
    return hmac.new(
        ops_token.encode("utf-8"),
        _SESSION_COOKIE_DOMAIN_TAG,
        hashlib.sha256,
    ).hexdigest()


def _extract_bearer_token(auth_header: str | None) -> str | None:
    if not auth_header:
        return None
    parts = auth_header.strip().split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    token = parts[1].strip()
    return token or None


def _is_cookie_secure(request: Request) -> bool:
    env_override = os.getenv("COOKIE_SECURE", "").strip().lower()
    if env_override in {"1", "true", "yes"}:
        return True
    if env_override in {"0", "false", "no"}:
        return False
    forwarded_proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    return request.url.scheme == "https" or forwarded_proto == "https"


def _login_required(settings: Settings) -> bool:
    return settings.OPS_LOGIN_REQUIRED and bool(settings.OPS_API_TOKEN.strip())


def _verify_credentials(
    *,
    auth_header: str | None,
    cookie_value: str | None,
    settings: Settings,
) -> bool:
    if not _login_required(settings):
        return True
    expected = settings.OPS_API_TOKEN.strip()

    bearer = _extract_bearer_token(auth_header)
    if bearer is not None and secrets.compare_digest(
        bearer.encode("utf-8"), expected.encode("utf-8")
    ):
        return True

    if cookie_value:
        expected_cookie = _derive_session_cookie(expected)
        if secrets.compare_digest(
            cookie_value.encode("utf-8"), expected_cookie.encode("utf-8")
        ):
            return True

    return False


async def require_ops_auth(request: Request) -> None:
    """FastAPI dependency protecting Ops, Brand, Metrics, and Eval-Report endpoints."""
    settings = get_app_settings(request)
    if not _verify_credentials(
        auth_header=request.headers.get("authorization"),
        cookie_value=request.cookies.get(OPS_COOKIE_NAME),
        settings=settings,
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )


def verify_ws_ops_auth(websocket: WebSocket, settings: Settings) -> bool:
    """Verify Ops auth for WebSocket upgrades using cookie or Authorization header only."""
    return _verify_credentials(
        auth_header=websocket.headers.get("authorization"),
        cookie_value=websocket.cookies.get(OPS_COOKIE_NAME),
        settings=settings,
    )


def _sign_call_pass(conversation_id: str, expires_at: int, settings: Settings) -> str:
    message = f"{_CALL_PASS_DOMAIN_TAG}:{conversation_id}:{expires_at}"
    return hmac.new(
        settings.DATA_ENCRYPTION_KEY.encode("utf-8"), message.encode("utf-8"), hashlib.sha256
    ).hexdigest()


def set_call_pass(
    request: Request, response: Response, conversation_id: UUID, settings: Settings
) -> None:
    """Let this browser join one conversation's call for a minute. It opens nothing else."""
    if not settings.DATA_ENCRYPTION_KEY:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Server encryption key is not configured",
        )
    expires_at = int(time.time()) + CALL_PASS_SECONDS
    # A cookie, not a query parameter: URLs end up in proxy logs.
    response.set_cookie(
        key=CALL_PASS_COOKIE_NAME,
        value=f"{expires_at}.{_sign_call_pass(str(conversation_id), expires_at, settings)}",
        max_age=CALL_PASS_SECONDS,
        httponly=True,
        samesite="strict",
        secure=_is_cookie_secure(request),
        path=f"/ws/voice/{conversation_id}",
    )


def verify_ws_call_pass(websocket: WebSocket, conversation_id: str, settings: Settings) -> bool:
    """True if the browser holds an unexpired pass for exactly this conversation."""
    expires_raw, _, signature = websocket.cookies.get(CALL_PASS_COOKIE_NAME, "").partition(".")
    if not settings.DATA_ENCRYPTION_KEY or not expires_raw.isascii() or not expires_raw.isdigit():
        return False
    expires_at = int(expires_raw)
    if expires_at < time.time():
        return False
    expected = _sign_call_pass(conversation_id, expires_at, settings)
    return secrets.compare_digest(signature.encode("utf-8"), expected.encode("utf-8"))


@router.get("/session")
async def session_info(request: Request) -> dict[str, bool]:
    """Tell the console whether it has a login at all."""
    return {"login_required": _login_required(get_app_settings(request))}


@router.post("/login")
async def login(body: LoginRequest, request: Request, response: Response) -> dict[str, Any]:
    """Authenticate an Ops Console operator and set an HttpOnly SameSite=Lax cookie."""
    settings = get_app_settings(request)
    if not _login_required(settings):
        return {"ok": True}
    expected = settings.OPS_API_TOKEN.strip()

    if not secrets.compare_digest(body.token.encode("utf-8"), expected.encode("utf-8")):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token",
        )

    cookie_value = _derive_session_cookie(expected)
    response.set_cookie(
        key=OPS_COOKIE_NAME,
        value=cookie_value,
        httponly=True,
        samesite="lax",
        secure=_is_cookie_secure(request),
        path="/",
    )
    return {"ok": True}


@router.post("/logout")
async def logout(request: Request, response: Response) -> dict[str, bool]:
    """Clear the Ops Console session cookie."""
    response.delete_cookie(
        key=OPS_COOKIE_NAME,
        httponly=True,
        samesite="lax",
        secure=_is_cookie_secure(request),
        path="/",
    )
    return {"ok": True}
