import { useCallback, useEffect, useRef, useState } from "react";
import { ArrowLeft, RefreshCw } from "lucide-react";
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
  retryOpsUnknownWrite,
  sendOpsReply,
  submitOpsWriteback,
  takeoverConversation,
} from "../lib/api";
import type {
  ActionResult,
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
  // A slow answer about one shipment must not show up under another one.
  const selectedIdRef = useRef<string | null>(null);
  selectedIdRef.current = selectedId;
  const [detail, setDetail] = useState<ConversationDetail | null>(null);
  const [compactAuditOpen, setCompactAuditOpen] = useState(false);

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

      // Stay on the open chat even if it left the list, or a refresh would drop a half-filled form.
      setSelectedId((prev) => prev ?? convData.items[0]?.id ?? null);
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        handleUnauthorized();
      } else {
        setLoadError(err instanceof Error ? err.message : "Failed to load operations data.");
      }
    } finally {
      setLoadingList(false);
    }
  }, [filters, handleUnauthorized, includeEval, onAuthChanged]);

  const loadDetail = useCallback(
    async (convId: string) => {
      setLoadingDetail(true);
      try {
        const data = await getConversationDetail(convId);
        if (selectedIdRef.current === convId) setDetail(data);
      } catch (err) {
        if (err instanceof UnauthorizedError) {
          handleUnauthorized();
        } else {
          setLoadError(
            err instanceof Error ? err.message : "Failed to load conversation detail.",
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
    setActionError(null);
  }, [selectedId]);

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

  const runAction = async (fn: () => Promise<unknown>): Promise<ActionResult> => {
    const convId = selectedId;
    if (!convId) return { ok: false, code: null };
    setActionPending(true);
    setActionError(null);
    try {
      let failure: unknown = null;
      try {
        await fn();
      } catch (err) {
        failure = err;
      }
      if (failure instanceof UnauthorizedError) {
        handleUnauthorized();
        return { ok: false, code: null };
      }
      // Reload after a failure too: a write with an unknown outcome changes the chat.
      await Promise.all([loadDashboard(), loadDetail(convId)]);
      if (failure === null) return { ok: true, code: null };
      if (selectedIdRef.current === convId) {
        setActionError(
          failure instanceof ApiError ? failure.detail : "Action failed. Please try again.",
        );
      }
      return { ok: false, code: failure instanceof ApiError ? failure.code : null };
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
        setActionError("Failed to start voice call.");
      }
    } finally {
      setActionPending(false);
    }
  };

  if (authRequired) {
    return (
      <div className="px-5 py-8">
        <LoginGate
          onSuccess={() => {
            setAuthRequired(false);
            onAuthChanged?.(true);
            void loadDashboard();
          }}
        />
      </div>
    );
  }

  return (
    <div className="flex min-h-dvh flex-col lg:h-dvh lg:overflow-hidden">
      {/* Top Bar */}
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-[#E5E7EB] bg-white px-5 py-3">
        <div className="flex items-center gap-3">
          <h1 className="text-base font-semibold text-[#14181F] text-balance">
            Operations queue
          </h1>
          <span className="inline-flex items-center gap-1.5 text-xs text-[#5A6577]">
            <span
              className={`size-1.5 rounded-full ${
                wsStatus === "connected"
                  ? "bg-[#15803D]"
                  : wsStatus === "reconnecting" || wsStatus === "connecting"
                    ? "bg-[#B45309]"
                    : "bg-[#94A3B8]"
              }`}
            />
            {wsStatus === "connected"
              ? "Live"
              : wsStatus === "connecting"
                ? "Connecting"
                : wsStatus === "reconnecting"
                  ? "Reconnecting"
                  : "Offline"}
          </span>
        </div>

        <div className="flex items-center gap-3">
          <label className="inline-flex cursor-pointer items-center gap-2 text-xs text-[#5A6577]">
            <input
              type="checkbox"
              checked={includeEval}
              onChange={(e) => handleToggleIncludeEval(e.target.checked)}
              className="size-3.5 rounded border-[#CBD5E1] accent-[#0F6E6E]"
            />
            <span>Include eval runs</span>
          </label>

          <button
            type="button"
            onClick={() => {
              void loadDashboard();
              if (selectedId) void loadDetail(selectedId);
            }}
            className="inline-flex h-8 items-center gap-1.5 rounded-md border border-[#E5E7EB] bg-white px-2.5 text-xs font-medium text-[#14181F] hover:bg-[#F6F7F8]"
          >
            <RefreshCw className={`size-3.5 text-[#5A6577] ${loadingList ? "animate-spin" : ""}`} />
            <span>Refresh</span>
          </button>
        </div>
      </header>

      {loadError && (
        <div className="border-b border-[#FECACA] bg-[#FEF2F2] px-5 py-2 text-xs text-[#B91C1C]">
          {loadError}
        </div>
      )}

      {/* Flat Hairline KPI Ledger */}
      <MetricsBar metrics={metrics} loading={loadingList} />

      {/* Edge-to-Edge Split Operational Workspace */}
      <div className="grid flex-1 grid-cols-1 divide-y divide-[#E5E7EB] lg:min-h-0 lg:grid-cols-[316px_minmax(0,1fr)] lg:divide-x lg:divide-y-0 xl:grid-cols-[316px_minmax(0,1fr)_328px]">
        <div className="min-h-[280px] lg:min-h-0">
          <ConversationList
            items={conversations}
            total={total}
            selectedId={selectedId}
            onSelect={(id) => {
              setSelectedId(id);
              setCompactAuditOpen(false);
            }}
            filters={filters}
            onFiltersChange={setFilters}
            brands={brands}
            loading={loadingList}
          />
        </div>

        {/* Center Pane (Conversation; switches to Audit Trail on <xl screens) */}
        <div className="min-h-[460px] lg:min-h-0">
          {detail ? (
            compactAuditOpen ? (
              <div className="flex h-full min-h-0 flex-col bg-white xl:hidden">
                <div className="border-b border-[#E5E7EB] px-4 py-2.5">
                  <button
                    type="button"
                    onClick={() => setCompactAuditOpen(false)}
                    className="inline-flex items-center gap-1.5 text-xs font-medium text-[#0F6E6E] hover:underline"
                  >
                    <ArrowLeft className="size-3.5" />
                    <span>Back to conversation</span>
                  </button>
                </div>
                <div className="flex-1 min-h-0">
                  <ShipmentTimeline awb={detail.awb} events={detail.timeline_events} />
                </div>
              </div>
            ) : (
              <ChatThread
                key={detail.id}
                detail={detail}
                allowedActions={
                  brands.find((brand) => brand.brand_name === detail.brand_name)?.allowed_actions
                }
                onTakeover={() =>
                  runAction(() => takeoverConversation(detail.id))
                }
                onRelease={() =>
                  runAction(() => releaseConversation(detail.id))
                }
                onSendReply={(text) =>
                  runAction(() => sendOpsReply(detail.id, text))
                }
                onWriteback={(payload) =>
                  runAction(() => submitOpsWriteback(detail.id, payload))
                }
                onRetryWrite={(payload) =>
                  runAction(() => retryOpsUnknownWrite(detail.id, payload))
                }
                onOpenVoiceModal={() => void handleStartVoiceCall()}
                onShowAuditTab={() => setCompactAuditOpen(true)}
                actionPending={actionPending || detail.id !== selectedId}
                actionError={actionError}
              />
            )
          ) : (
            <div className="flex h-full min-h-[320px] items-center justify-center bg-[#FAFBFC] p-6 text-center text-sm text-[#5A6577]">
              {loadingDetail
                ? "Loading conversation…"
                : "Select a shipment from the queue to view messages and take action."}
            </div>
          )}
        </div>

        {/* Wide-screen side-by-side Audit Trail */}
        <div className="hidden min-h-0 xl:block">
          {detail ? (
            <ShipmentTimeline awb={detail.awb} events={detail.timeline_events} />
          ) : (
            <div className="flex h-full items-center justify-center bg-white p-6 text-center text-xs text-[#7C8798]">
              Audit trail appears when a shipment is selected.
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
