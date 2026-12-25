"""In-memory WebSocket connection hub for live Ops Console updates."""

import logging
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.api.auth import get_app_settings, get_ws_manager, verify_ws_ops_auth

logger = logging.getLogger(__name__)

router = APIRouter(tags=["ws"])


class ConnectionManager:
    """Tracks active Ops WebSocket clients and broadcasts JSON events safely."""

    def __init__(self) -> None:
        self._connections: set[WebSocket] = set()

    @property
    def connection_count(self) -> int:
        """Return count of currently connected WebSocket clients."""
        return len(self._connections)

    async def connect(self, websocket: WebSocket) -> None:
        """Accept and register a WebSocket connection."""
        await websocket.accept()
        self._connections.add(websocket)

    def disconnect(self, websocket: WebSocket) -> None:
        """Unregister a WebSocket connection if present."""
        self._connections.discard(websocket)

    async def broadcast(self, event: dict[str, Any]) -> None:
        """Send a JSON event to all active connections, dropping dead sockets silently."""
        dead: list[WebSocket] = []
        for ws in list(self._connections):
            try:
                await ws.send_json(event)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._connections.discard(ws)


@router.websocket("/ws/ops")
async def ws_ops_endpoint(websocket: WebSocket) -> None:
    """Ops Console live updates stream gated by cookie or Authorization header."""
    settings = get_app_settings(websocket)
    if not verify_ws_ops_auth(websocket, settings):
        await websocket.close(code=1008)
        return

    manager: ConnectionManager | None = get_ws_manager(websocket)
    if manager is None:
        manager = ConnectionManager()

    await manager.connect(websocket)
    try:
        while True:
            text = await websocket.receive_text()
            if text.strip().lower() == "ping":
                await websocket.send_json({"event": "pong"})
    except WebSocketDisconnect:
        manager.disconnect(websocket)
    except Exception:
        manager.disconnect(websocket)
