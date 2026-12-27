import { useCallback, useEffect, useRef, useState } from "react";
import type { VoiceFrame } from "./types";
import { buildWsUrl } from "./useOpsSocket";

const TARGET_INPUT_RATE = 16000;
const OUTPUT_SAMPLE_RATE = 24000;

export interface VoiceTranscriptEntry {
  id: string;
  role: "customer" | "agent";
  text: string;
  timestamp: string;
}

export interface VoiceToolEvent {
  id: string;
  name: string;
  result: Record<string, unknown>;
  timestamp: string;
}

export type VoiceCallStatus =
  | "idle"
  | "connecting"
  | "connected"
  | "interrupted"
  | "ended"
  | "error";

function downsampleFloat32ToInt16(
  input: Float32Array,
  sourceSampleRate: number,
  targetSampleRate: number,
): ArrayBuffer {
  if (sourceSampleRate === targetSampleRate) {
    const out = new Int16Array(input.length);
    for (let i = 0; i < input.length; i++) {
      const s = Math.max(-1, Math.min(1, input[i]));
      out[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
    }
    return out.buffer;
  }

  const ratio = sourceSampleRate / targetSampleRate;
  const newLength = Math.max(1, Math.round(input.length / ratio));
  const out = new Int16Array(newLength);
  let offsetResult = 0;
  let offsetBuffer = 0;

  while (offsetResult < out.length) {
    const nextOffsetBuffer = Math.round((offsetResult + 1) * ratio);
    let accum = 0;
    let count = 0;
    for (let i = offsetBuffer; i < nextOffsetBuffer && i < input.length; i++) {
      accum += input[i];
      count += 1;
    }
    const sample = count > 0 ? accum / count : 0;
    const clamped = Math.max(-1, Math.min(1, sample));
    out[offsetResult] = clamped < 0 ? clamped * 0x8000 : clamped * 0x7fff;
    offsetResult += 1;
    offsetBuffer = nextOffsetBuffer;
  }

  return out.buffer;
}

function int16PcmToFloat32(buffer: ArrayBuffer): Float32Array {
  const view = new DataView(buffer);
  const sampleCount = Math.floor(buffer.byteLength / 2);
  const out = new Float32Array(sampleCount);
  for (let i = 0; i < sampleCount; i++) {
    const sample = view.getInt16(i * 2, true);
    out[i] = sample < 0 ? sample / 0x8000 : sample / 0x7fff;
  }
  return out;
}

export function useVoiceCall(
  conversationId: string | null,
  isOpen: boolean,
  onUnauthorized?: () => void,
) {
  const [status, setStatus] = useState<VoiceCallStatus>("idle");
  const [micActive, setMicActive] = useState(false);
  const [micMuted, setMicMuted] = useState(false);
  const [micWarning, setMicWarning] = useState<string | null>(null);
  const [errorCode, setErrorCode] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [transcripts, setTranscripts] = useState<VoiceTranscriptEntry[]>([]);
  const [toolEvents, setToolEvents] = useState<VoiceToolEvent[]>([]);

  const wsRef = useRef<WebSocket | null>(null);
  const captureCtxRef = useRef<AudioContext | null>(null);
  const playbackCtxRef = useRef<AudioContext | null>(null);
  const mediaStreamRef = useRef<MediaStream | null>(null);
  const processorRef = useRef<ScriptProcessorNode | null>(null);
  const sourceRef = useRef<MediaStreamAudioSourceNode | null>(null);
  const nextPlayTimeRef = useRef<number>(0);
  const activeSourcesRef = useRef<Set<AudioBufferSourceNode>>(new Set());
  const micMutedRef = useRef(false);
  const onUnauthorizedRef = useRef(onUnauthorized);

  useEffect(() => {
    micMutedRef.current = micMuted;
  }, [micMuted]);

  useEffect(() => {
    onUnauthorizedRef.current = onUnauthorized;
  }, [onUnauthorized]);

  const stopPlaybackQueue = useCallback(() => {
    for (const src of activeSourcesRef.current) {
      try {
        src.stop();
      } catch {
        // Ignore already stopped audio nodes.
      }
    }
    activeSourcesRef.current.clear();
    if (playbackCtxRef.current) {
      nextPlayTimeRef.current = playbackCtxRef.current.currentTime;
    } else {
      nextPlayTimeRef.current = 0;
    }
  }, []);

  const cleanupAudio = useCallback(() => {
    stopPlaybackQueue();

    if (processorRef.current) {
      processorRef.current.onaudioprocess = null;
      processorRef.current.disconnect();
      processorRef.current = null;
    }
    if (sourceRef.current) {
      sourceRef.current.disconnect();
      sourceRef.current = null;
    }
    if (mediaStreamRef.current) {
      for (const track of mediaStreamRef.current.getTracks()) {
        track.stop();
      }
      mediaStreamRef.current = null;
    }
    if (captureCtxRef.current) {
      void captureCtxRef.current.close().catch(() => undefined);
      captureCtxRef.current = null;
    }
    if (playbackCtxRef.current) {
      void playbackCtxRef.current.close().catch(() => undefined);
      playbackCtxRef.current = null;
    }
    setMicActive(false);
  }, [stopPlaybackQueue]);

  const schedulePcmPlayback = useCallback((pcmBuffer: ArrayBuffer) => {
    if (pcmBuffer.byteLength < 2) return;
    let ctx = playbackCtxRef.current;
    if (!ctx) {
      ctx = new AudioContext({ sampleRate: OUTPUT_SAMPLE_RATE });
      playbackCtxRef.current = ctx;
      nextPlayTimeRef.current = ctx.currentTime;
    }
    if (ctx.state === "suspended") {
      void ctx.resume().catch(() => undefined);
    }

    const floats = int16PcmToFloat32(pcmBuffer);
    if (floats.length === 0) return;

    const audioBuffer = ctx.createBuffer(1, floats.length, OUTPUT_SAMPLE_RATE);
    audioBuffer.copyToChannel(new Float32Array(floats), 0);

    const source = ctx.createBufferSource();
    source.buffer = audioBuffer;
    source.connect(ctx.destination);

    const startAt = Math.max(ctx.currentTime + 0.02, nextPlayTimeRef.current);
    source.start(startAt);
    nextPlayTimeRef.current = startAt + audioBuffer.duration;

    activeSourcesRef.current.add(source);
    source.onended = () => {
      activeSourcesRef.current.delete(source);
    };
  }, []);

  const startMicCapture = useCallback(async (ws: WebSocket) => {
    if (!navigator.mediaDevices?.getUserMedia) {
      setMicWarning("Microphone API unavailable; use the text fallback input below.");
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          channelCount: 1,
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
        },
      });
      if (ws.readyState !== WebSocket.OPEN) {
        for (const t of stream.getTracks()) t.stop();
        return;
      }

      mediaStreamRef.current = stream;
      const ctx = new AudioContext();
      captureCtxRef.current = ctx;
      if (ctx.state === "suspended") {
        await ctx.resume();
      }

      const source = ctx.createMediaStreamSource(stream);
      sourceRef.current = source;

      // ScriptProcessorNode provides broad localhost/browser compatibility without an external worklet file.
      const processor = ctx.createScriptProcessor(4096, 1, 1);
      processorRef.current = processor;

      const silentGain = ctx.createGain();
      silentGain.gain.value = 0;

      processor.onaudioprocess = (event) => {
        if (micMutedRef.current) return;
        if (ws.readyState !== WebSocket.OPEN) return;
        const channelData = event.inputBuffer.getChannelData(0);
        const pcm16 = downsampleFloat32ToInt16(
          channelData,
          ctx.sampleRate,
          TARGET_INPUT_RATE,
        );
        ws.send(pcm16);
      };

      source.connect(processor);
      processor.connect(silentGain);
      silentGain.connect(ctx.destination);
      setMicActive(true);
      setMicWarning(null);
    } catch (err) {
      const msg =
        err instanceof Error ? err.message : "Microphone access denied";
      setMicWarning(
        `Microphone unavailable (${msg}). You can still test using the text fallback below.`,
      );
      setMicActive(false);
    }
  }, []);

  useEffect(() => {
    if (!isOpen || !conversationId) {
      return;
    }

    let disposed = false;
    setStatus("connecting");
    setErrorCode(null);
    setErrorMessage(null);
    setMicWarning(null);
    setTranscripts([]);
    setToolEvents([]);
    setMicMuted(false);

    const ws = new WebSocket(buildWsUrl(`/ws/voice/${encodeURIComponent(conversationId)}`));
    ws.binaryType = "arraybuffer";
    wsRef.current = ws;

    ws.onmessage = (evt) => {
      if (disposed) return;
      if (evt.data instanceof ArrayBuffer) {
        schedulePcmPlayback(evt.data);
        return;
      }
      if (typeof evt.data !== "string") return;

      let frame: VoiceFrame;
      try {
        frame = JSON.parse(evt.data) as VoiceFrame;
      } catch {
        return;
      }

      if (frame.type === "status") {
        if (frame.status === "connecting") {
          setStatus("connecting");
        } else if (frame.status === "connected") {
          setStatus("connected");
          void startMicCapture(ws);
        } else if (frame.status === "interrupted") {
          stopPlaybackQueue();
          setStatus("interrupted");
          window.setTimeout(() => {
            if (!disposed && ws.readyState === WebSocket.OPEN) {
              setStatus("connected");
            }
          }, 300);
        } else if (["go_away", "opt_out", "time_limit"].includes(frame.status)) {
          setStatus("ended");
        }
      } else if (frame.type === "transcript") {
        setTranscripts((prev) => {
          const last = prev[prev.length - 1];
          const nowTime = new Date().toLocaleTimeString([], {
            hour: "2-digit",
            minute: "2-digit",
            second: "2-digit",
          });
          if (last && last.role === frame.role) {
            const sep =
              last.text.endsWith(" ") || frame.text.startsWith(" ") ? "" : " ";
            const merged = {
              ...last,
              text: `${last.text}${sep}${frame.text}`.trim(),
              timestamp: nowTime,
            };
            return [...prev.slice(0, -1), merged];
          }
          return [
            ...prev,
            {
              id: `${Date.now()}-${prev.length}`,
              role: frame.role,
              text: frame.text,
              timestamp: nowTime,
            },
          ];
        });
      } else if (frame.type === "tool") {
        setToolEvents((prev) => [
          ...prev,
          {
            id: `${Date.now()}-${prev.length}`,
            name: frame.name,
            result: frame.result,
            timestamp: new Date().toLocaleTimeString([], {
              hour: "2-digit",
              minute: "2-digit",
              second: "2-digit",
            }),
          },
        ]);
      } else if (frame.type === "error") {
        setErrorCode(frame.code);
        setErrorMessage(frame.message);
        setStatus("error");
      }
    };

    ws.onclose = (evt) => {
      cleanupAudio();
      if (disposed) return;
      if (evt.code === 1008) {
        if (evt.reason?.toLowerCase().includes("unauthorized")) {
          onUnauthorizedRef.current?.();
        }
        setErrorCode("rejected");
        setErrorMessage(
          evt.reason || "Voice session closed: conversation is ineligible or unauthorized.",
        );
        setStatus("error");
        return;
      }
      setStatus((prev) => (prev === "error" ? "error" : "ended"));
    };

    ws.onerror = () => {
      if (disposed) return;
      setStatus("error");
      setErrorMessage((prev) => prev || "WebSocket connection to voice bridge failed.");
    };

    return () => {
      disposed = true;
      cleanupAudio();
      if (ws.readyState === WebSocket.OPEN) {
        try {
          ws.send(JSON.stringify({ type: "hangup" }));
        } catch {
          // Ignore send failure during unmount.
        }
      }
      ws.onmessage = null;
      ws.onclose = null;
      ws.onerror = null;
      ws.close();
      wsRef.current = null;
    };
  }, [conversationId, isOpen, cleanupAudio, schedulePcmPlayback, startMicCapture, stopPlaybackQueue]);

  const sendTextFallback = useCallback((text: string) => {
    const cleaned = text.trim();
    const ws = wsRef.current;
    if (!cleaned || !ws || ws.readyState !== WebSocket.OPEN) return false;
    ws.send(JSON.stringify({ type: "text", text: cleaned }));
    setTranscripts((prev) => [
      ...prev,
      {
        id: `${Date.now()}-${prev.length}`,
        role: "customer",
        text: cleaned,
        timestamp: new Date().toLocaleTimeString([], {
          hour: "2-digit",
          minute: "2-digit",
          second: "2-digit",
        }),
      },
    ]);
    return true;
  }, []);

  const hangup = useCallback(() => {
    const ws = wsRef.current;
    cleanupAudio();
    if (ws && ws.readyState === WebSocket.OPEN) {
      try {
        ws.send(JSON.stringify({ type: "hangup" }));
      } catch {
        // Ignore hangup send errors.
      }
      ws.close(1000);
    }
    setStatus("ended");
  }, [cleanupAudio]);

  return {
    status,
    micActive,
    micMuted,
    setMicMuted,
    micWarning,
    errorCode,
    errorMessage,
    transcripts,
    toolEvents,
    sendTextFallback,
    hangup,
  };
}
