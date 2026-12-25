import { useEffect, useRef, useState } from "react";
import type { OpsWsEvent } from "./types";

export type SocketStatus = "connecting" | "connected" | "reconnecting" | "disconnected";

interface UseOpsSocketOptions {
  enabled: boolean;
  onEvent: (event: OpsWsEvent) => void;
  onUnauthorized?: () => void;
}

export function buildWsUrl(path: string): string {
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  return `${proto}//${window.location.host}${path}`;
}

export function useOpsSocket({
  enabled,
  onEvent,
  onUnauthorized,
}: UseOpsSocketOptions): SocketStatus {
  const [status, setStatus] = useState<SocketStatus>(
    enabled ? "connecting" : "disconnected",
  );
  const onEventRef = useRef(onEvent);
  const onUnauthorizedRef = useRef(onUnauthorized);

  useEffect(() => {
    onEventRef.current = onEvent;
  }, [onEvent]);

  useEffect(() => {
    onUnauthorizedRef.current = onUnauthorized;
  }, [onUnauthorized]);

  useEffect(() => {
    if (!enabled) {
      setStatus("disconnected");
      return;
    }

    let disposed = false;
    let ws: WebSocket | null = null;
    let reconnectTimer: number | null = null;
    let pingTimer: number | null = null;
    let attempt = 0;

    const clearTimers = () => {
      if (reconnectTimer !== null) {
        window.clearTimeout(reconnectTimer);
        reconnectTimer = null;
      }
      if (pingTimer !== null) {
        window.clearInterval(pingTimer);
        pingTimer = null;
      }
    };

    const connect = () => {
      if (disposed) return;
      setStatus(attempt === 0 ? "connecting" : "reconnecting");

      try {
        ws = new WebSocket(buildWsUrl("/ws/ops"));
      } catch {
        scheduleReconnect();
        return;
      }

      ws.onopen = () => {
        if (disposed) {
          ws?.close();
          return;
        }
        attempt = 0;
        setStatus("connected");
        pingTimer = window.setInterval(() => {
          if (ws && ws.readyState === WebSocket.OPEN) {
            ws.send("ping");
          }
        }, 25000);
      };

      ws.onmessage = (evt) => {
        if (typeof evt.data !== "string") return;
        try {
          const parsed = JSON.parse(evt.data) as OpsWsEvent;
          if (parsed && parsed.event && parsed.event !== "pong") {
            onEventRef.current(parsed);
          }
        } catch {
          // Ignore malformed non-JSON messages.
        }
      };

      ws.onclose = (evt) => {
        clearTimers();
        if (disposed) return;
        if (evt.code === 1008) {
          setStatus("disconnected");
          onUnauthorizedRef.current?.();
          return;
        }
        scheduleReconnect();
      };

      ws.onerror = () => {
        // Let onclose drive reconnect backoff.
      };
    };

    const scheduleReconnect = () => {
      if (disposed) return;
      attempt += 1;
      const delayMs = Math.min(30000, 1000 * Math.pow(2, Math.min(attempt - 1, 5)));
      setStatus("reconnecting");
      reconnectTimer = window.setTimeout(connect, delayMs);
    };

    connect();

    return () => {
      disposed = true;
      clearTimers();
      if (ws) {
        ws.onopen = null;
        ws.onmessage = null;
        ws.onclose = null;
        ws.onerror = null;
        ws.close();
      }
    };
  }, [enabled]);

  return status;
}
