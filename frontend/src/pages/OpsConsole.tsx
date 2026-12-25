import { useCallback, useEffect, useState } from "react";
import { RefreshCw, Wifi, WifiOff } from "lucide-react";
import { ChatThread } from "../components/ChatThread";
import { ConversationList } from "../components/ConversationList";
import { LoginGate } from "../components/LoginGate";
import { MetricsBar } from "../components/MetricsBar";
import { ShipmentTimeline } from "../components/ShipmentTimeline";
import { VoiceCallModal } from "../components/VoiceCallModal";
import {
  ApiError,
  type ConversationFilters,
  UnauthorizedError,
  escalateConversationToVoice,
  getConversationDetail,
  getMetrics,
  listBrands,
  listConversations,
  releaseConversation,
  sendOpsReply,
  takeoverConversation,
} from "../lib/api";
import type {
  BrandConfig,
  ConversationDetail,
  ConversationSummary,
  MetricsResponse,
} from "../lib/types";
import { useOpsSocket } from "../lib/useOpsSocket";

interface OpsConsoleProps {
  onAuthChanged?: (authenticated: boolean) => void;
}

export function OpsConsole({ onAuthChanged }: OpsConsoleProps) {
  const [authRequired, setAuthRequired] = useState(false);
  const [includeEval, setIncludeEval] = useState(false);
  const [filters, setFilters] = useState<ConversationFilters>({
    include_eval: false,
    limit: 50,
  });

  const [metrics, setMetrics] = useState<MetricsResponse | null>(null);
  const [brands, setBrands] = useState<BrandConfig[]>([]);
  const [conversations, setConversations] = useState<ConversationSummary[]>([]);
  const [total, setTotal] = useState(0);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<ConversationDetail | null>(null);

  const [loadingList, setLoadingList] = useState(true);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [actionPending, setActionPending] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [voiceModalOpen, setVoiceModalOpen] = useState(false);

  const handleUnauthorized = useCallback(() => {
    setAuthRequired(true);
    onAuthChanged?.(false);
  }, [onAuthChanged]);

  const loadDashboard = useCallback(async () => {
    setLoadingList(true);
    setLoadError(null);
    try {
      const [metricsData, convData, brandData] = await Promise.all([
        getMetrics(includeEval),
        listConversations({ ...filters, include_eval: includeEval }),
        listBrands(),
      ]);
      setAuthRequired(false);
      onAuthChanged?.(true);
      setMetrics(metricsData);
      setConversations(convData.items);
      setTotal(convData.total);
      setBrands(brandData);

      setSelectedId((prev) => {
        if (prev && convData.items.some((item) => item.id === prev)) {
          return prev;
        }
        return convData.items[0]?.id ?? null;
      });
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        handleUnauthorized();
      } else {
        setLoadError(err instanceof Error ? err.message : "Failed to load Ops data");
      }
    } finally {
      setLoadingList(false);
    }
  }, [filters, handleUnauthorized, includeEval, onAuthChanged]);

  const loadDetail = useCallback(
    async (convId: string) => {
      setLoadingDetail(true);
      setActionError(null);
      try {
        const data = await getConversationDetail(convId);
        setDetail(data);
      } catch (err) {
        if (err instanceof UnauthorizedError) {
          handleUnauthorized();
        } else {
          setActionError(
            err instanceof Error ? err.message : "Failed to load conversation detail",
          );
        }
      } finally {
        setLoadingDetail(false);
      }
    },
    [handleUnauthorized],
  );

  useEffect(() => {
    void loadDashboard();
  }, [loadDashboard]);

  useEffect(() => {
    if (!authRequired && selectedId) {
      void loadDetail(selectedId);
    } else if (!selectedId) {
      setDetail(null);
    }
  }, [authRequired, selectedId, loadDetail]);

  const wsStatus = useOpsSocket({
    enabled: !authRequired,
    onUnauthorized: handleUnauthorized,
    onEvent: useCallback(
      (evt) => {
        void loadDashboard();
        if (selectedId && (!evt.conversation_id || evt.conversation_id === selectedId)) {
          void loadDetail(selectedId);
        }
      },
      [loadDashboard, loadDetail, selectedId],
    ),
  });

  const handleToggleIncludeEval = (next: boolean) => {
    setIncludeEval(next);
    setFilters((prev) => ({ ...prev, include_eval: next }));
  };

  const runAction = async (fn: () => Promise<void>) => {
    if (!selectedId) return;
    setActionPending(true);
    setActionError(null);
    try {
      await fn();
      await Promise.all([loadDashboard(), loadDetail(selectedId)]);
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        handleUnauthorized();
      } else if (err instanceof ApiError) {
        setActionError(err.detail);
      } else {
        setActionError("Action failed. Please try again.");
      }
    } finally {
      setActionPending(false);
    }
  };

  const handleStartVoiceCall = async () => {
    if (!selectedId) return;
    setActionPending(true);
    setActionError(null);
    try {
      await escalateConversationToVoice(selectedId);
      await Promise.all([loadDashboard(), loadDetail(selectedId)]);
      setVoiceModalOpen(true);
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        handleUnauthorized();
      } else if (err instanceof ApiError) {
        setActionError(err.detail);
      } else {
        setActionError("Failed to initiate voice escalation.");
      }
    } finally {
      setActionPending(false);
    }
  };

  if (authRequired) {
    return (
      <LoginGate
        onSuccess={() => {
          setAuthRequired(false);
          onAuthChanged?.(true);
          void loadDashboard();
        }}
      />
    );
  }

  return (
    <div className="space-y-5">
      {/* Top Action & Socket Bar */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-lg font-bold tracking-tight text-slate-900">
            NDR Operations Console
          </h1>
          <p className="text-xs text-slate-500">
            Real-time COD rescue queue with Option A zero-PII audit inspection & Gemini
            Live escalation
          </p>
        </div>

        <div className="flex items-center gap-2.5">
          <span
            className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs font-medium ${
              wsStatus === "connected"
                ? "border-emerald-200 bg-emerald-50 text-emerald-700"
                : wsStatus === "reconnecting" || wsStatus === "connecting"
                  ? "border-amber-200 bg-amber-50 text-amber-700"
                  : "border-slate-200 bg-white text-slate-600"
            }`}
          >
            {wsStatus === "connected" ? (
              <Wifi className="h-3.5 w-3.5" />
            ) : (
              <WifiOff className="h-3.5 w-3.5" />
            )}
            <span>WS: {wsStatus}</span>
          </span>

          <button
            type="button"
            onClick={() => {
              void loadDashboard();
              if (selectedId) void loadDetail(selectedId);
            }}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loadingList ? "animate-spin" : ""}`} />
            <span>Refresh</span>
          </button>
        </div>
      </div>

      {loadError && (
        <div className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-xs text-rose-700">
          {loadError}
        </div>
      )}

      {/* KPI Metrics Bar */}
      <MetricsBar
        metrics={metrics}
        includeEval={includeEval}
        onToggleIncludeEval={handleToggleIncludeEval}
        loading={loadingList}
      />

      {/* Split Operational Workspace */}
      <div className="grid grid-cols-1 gap-4 lg:h-[calc(100vh-300px)] lg:min-h-[540px] lg:grid-cols-12">
        <div className="lg:col-span-4 lg:h-full lg:min-h-0">
          <ConversationList
            items={conversations}
            total={total}
            selectedId={selectedId}
            onSelect={setSelectedId}
            filters={filters}
            onFiltersChange={setFilters}
            brands={brands}
            loading={loadingList}
          />
        </div>

        <div className="lg:col-span-5 lg:h-full lg:min-h-0">
          {detail ? (
            <ChatThread
              detail={detail}
              onTakeover={() => runAction(() => takeoverConversation(detail.id).then(() => undefined))}
              onRelease={() => runAction(() => releaseConversation(detail.id).then(() => undefined))}
              onSendReply={(text) =>
                runAction(() => sendOpsReply(detail.id, text).then(() => undefined))
              }
              onOpenVoiceModal={() => void handleStartVoiceCall()}
              actionPending={actionPending || loadingDetail}
              actionError={actionError}
            />
          ) : (
            <div className="flex h-full min-h-[320px] items-center justify-center rounded-xl border border-[#E9ECEF] bg-white p-6 text-center text-sm text-slate-500">
              {loadingDetail
                ? "Loading conversation…"
                : "Select a conversation from the queue to inspect messages and timeline."}
            </div>
          )}
        </div>

        <div className="lg:col-span-3 lg:h-full lg:min-h-0">
          {detail ? (
            <ShipmentTimeline awb={detail.awb} events={detail.timeline_events} />
          ) : (
            <div className="flex h-full min-h-[240px] items-center justify-center rounded-xl border border-[#E9ECEF] bg-white p-6 text-center text-xs text-slate-400">
              Shipment audit timeline appears here
            </div>
          )}
        </div>
      </div>

      <VoiceCallModal
        conversationId={detail?.id ?? null}
        awb={detail?.awb}
        brandName={detail?.brand_name}
        isOpen={voiceModalOpen}
        onClose={() => {
          setVoiceModalOpen(false);
          if (selectedId) {
            void loadDashboard();
            void loadDetail(selectedId);
          }
        }}
        onUnauthorized={handleUnauthorized}
      />
    </div>
  );
}
