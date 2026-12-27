import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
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
  ConversationListItem,
  MetricsResponse,
} from "../lib/types";
import { useOpsSocket } from "../lib/useOpsSocket";

const REFRESH_MS = 10_000;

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
  const [conversations, setConversations] = useState<ConversationListItem[]>([]);
  const [total, setTotal] = useState(0);
  const [attentionTotal, setAttentionTotal] = useState(0);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  // A slow answer about one shipment must not show up under another one.
  const selectedIdRef = useRef<string | null>(null);
  selectedIdRef.current = selectedId;
  const [detail, setDetail] = useState<ConversationDetail | null>(null);
  const [compactAuditOpen, setCompactAuditOpen] = useState(false);
  // Narrow screens show the queue or the chat, not both. Only a tap opens the chat there,
  // because the first row is selected by itself on load.
  const [mobileChatOpen, setMobileChatOpen] = useState(false);
  const chatPaneRef = useRef<HTMLDivElement>(null);
  const queueScrollRef = useRef(0);
  // Only the newest request may update the screen; an older, slower one would undo it.
  const listSeqRef = useRef(0);
  const detailSeqRef = useRef(0);
  const refreshingRef = useRef(false);

  const [loadingList, setLoadingList] = useState(true);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [actionPending, setActionPending] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [voiceModalOpen, setVoiceModalOpen] = useState(false);
  const actionPendingRef = useRef(false);
  actionPendingRef.current = actionPending;

  const handleUnauthorized = useCallback(() => {
    setAuthRequired(true);
    onAuthChanged?.(false);
  }, [onAuthChanged]);

  const loadQueue = useCallback(async () => {
    const seq = ++listSeqRef.current;
    try {
      const [metricsData, convData] = await Promise.all([
        getMetrics(includeEval),
        listConversations({ ...filters, include_eval: includeEval }),
      ]);
      if (seq !== listSeqRef.current) return;
      setLoadError(null);
      setAuthRequired(false);
      onAuthChanged?.(true);
      setMetrics(metricsData);
      setTotal(convData.total);
      setAttentionTotal(convData.attention_total);

      const limit = filters.limit ?? convData.limit;
      if (convData.items.length === 0 && convData.offset > 0) {
        // The page emptied while it was open, so go to the last one that has rows.
        const lastPage = Math.max(0, Math.ceil(convData.total / limit) - 1);
        setFilters((prev) => ({ ...prev, offset: lastPage * limit }));
        return;
      }
      setConversations(convData.items);

      // Stay on the open chat even if it left the list, or a refresh would drop a half-filled form.
      setSelectedId((prev) => prev ?? convData.items[0]?.id ?? null);
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        handleUnauthorized();
      } else if (seq === listSeqRef.current) {
        setLoadError(err instanceof Error ? err.message : "Failed to load operations data.");
      }
    } finally {
      if (seq === listSeqRef.current) setLoadingList(false);
    }
  }, [filters, handleUnauthorized, includeEval, onAuthChanged]);

  const loadBrands = useCallback(async () => {
    try {
      setBrands(await listBrands());
    } catch (err) {
      if (err instanceof UnauthorizedError) handleUnauthorized();
      else setLoadError(err instanceof Error ? err.message : "Failed to load brands.");
    }
  }, [handleUnauthorized]);

  const loadDashboard = useCallback(async () => {
    setLoadingList(true);
    await Promise.all([loadQueue(), loadBrands()]);
  }, [loadBrands, loadQueue]);

  const loadDetail = useCallback(
    async (convId: string) => {
      if (selectedIdRef.current !== convId) return;
      const seq = ++detailSeqRef.current;
      setLoadingDetail(true);
      try {
        const data = await getConversationDetail(convId);
        if (seq === detailSeqRef.current && selectedIdRef.current === convId) setDetail(data);
      } catch (err) {
        if (err instanceof UnauthorizedError) {
          handleUnauthorized();
        } else if (seq === detailSeqRef.current) {
          setLoadError(
            err instanceof Error ? err.message : "Failed to load conversation detail.",
          );
        }
      } finally {
        if (seq === detailSeqRef.current) setLoadingDetail(false);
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

  // The worker runs in another process and can't push its changes, so look for them.
  useEffect(() => {
    if (authRequired) return;
    const refresh = async () => {
      if (
        document.visibilityState !== "visible" ||
        actionPendingRef.current ||
        refreshingRef.current
      ) {
        return;
      }
      refreshingRef.current = true;
      try {
        const openId = selectedIdRef.current;
        await Promise.all([loadQueue(), openId ? loadDetail(openId) : null]);
      } finally {
        refreshingRef.current = false;
      }
    };
    const onVisible = () => void refresh();
    const timer = window.setInterval(() => void refresh(), REFRESH_MS);
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [authRequired, loadDetail, loadQueue]);

  // Below the lg breakpoint the page itself scrolls, so a swapped pane keeps the old position.
  useLayoutEffect(() => {
    if (window.matchMedia("(min-width: 1024px)").matches) return;
    if (mobileChatOpen) chatPaneRef.current?.scrollIntoView();
    else window.scrollTo({ top: queueScrollRef.current });
  }, [mobileChatOpen]);

  const wsStatus = useOpsSocket({
    enabled: !authRequired,
    onUnauthorized: handleUnauthorized,
    onEvent: useCallback(
      (evt) => {
        void loadQueue();
        if (selectedId && (!evt.conversation_id || evt.conversation_id === selectedId)) {
          void loadDetail(selectedId);
        }
      },
      [loadQueue, loadDetail, selectedId],
    ),
  });

  const handleToggleIncludeEval = (next: boolean) => {
    setIncludeEval(next);
    setFilters((prev) => ({ ...prev, include_eval: next, offset: 0 }));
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

  const handleRing = async (joinMyself: boolean) => {
    if (!selectedId) return;
    setActionPending(true);
    setActionError(null);
    try {
      await escalateConversationToVoice(selectedId);
      await Promise.all([loadDashboard(), loadDetail(selectedId)]);
      if (joinMyself) setVoiceModalOpen(true);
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
      <header className="flex flex-wrap items-center justify-between gap-x-2 gap-y-1 border-b border-[#E5E7EB] bg-white px-4 py-2.5 sm:px-5">
        <div className="flex items-center gap-2 sm:gap-3">
          <h1 className="text-base font-semibold text-[#14181F] sm:text-lg">
            Operations queue
          </h1>
          <span className="inline-flex items-center gap-1.5 text-[13px] text-[#5A6577]">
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

        <div className="flex items-center gap-2 sm:gap-3">
          <label className="inline-flex cursor-pointer items-center gap-1.5 text-xs sm:gap-2 sm:text-[13px] text-[#5A6577]">
            <input
              type="checkbox"
              checked={includeEval}
              onChange={(e) => handleToggleIncludeEval(e.target.checked)}
              className="size-4 rounded border-[#CBD5E1] accent-[#0F6E6E]"
            />
            <span>Include eval runs</span>
          </label>

          <button
            type="button"
            onClick={() => {
              void loadDashboard();
              if (selectedId) void loadDetail(selectedId);
            }}
            className="inline-flex h-9 items-center gap-1.5 rounded-md border border-rule-strong bg-white px-2.5 text-[13px] font-medium text-[#14181F] hover:bg-[#F6F7F8]"
          >
            <RefreshCw className={`size-3.5 text-[#5A6577] ${loadingList ? "animate-spin" : ""}`} />
            <span className="sr-only sm:not-sr-only">Refresh</span>
          </button>
        </div>
      </header>

      {loadError && (
        <div className="border-b border-[#FECACA] bg-[#FEF2F2] px-5 py-2 text-xs text-[#B91C1C]">
          {loadError}
        </div>
      )}

      <MetricsBar metrics={metrics} />

      <div className="grid flex-1 grid-cols-1 divide-y divide-[#E5E7EB] lg:min-h-0 lg:grid-cols-[320px_minmax(0,1fr)] lg:divide-x lg:divide-y-0 xl:grid-cols-[320px_minmax(0,1fr)_312px]">
        <div className={`min-h-[280px] lg:block lg:min-h-0 ${mobileChatOpen ? "hidden" : ""}`}>
          <ConversationList
            items={conversations}
            total={total}
            attentionTotal={attentionTotal}
            selectedId={selectedId}
            onSelect={(id) => {
              queueScrollRef.current = window.scrollY;
              setSelectedId(id);
              setCompactAuditOpen(false);
              setMobileChatOpen(true);
            }}
            filters={filters}
            onFiltersChange={setFilters}
            brands={brands}
            loading={loadingList}
          />
        </div>

        {/* Center Pane (Conversation; switches to Audit Trail on <xl screens) */}
        <div
          ref={chatPaneRef}
          className={`h-dvh min-h-0 flex-col lg:flex lg:h-auto ${mobileChatOpen ? "flex" : "hidden"}`}
        >
          <div className="border-b border-[#E5E7EB] bg-white px-4 lg:hidden">
            <button
              type="button"
              onClick={() => setMobileChatOpen(false)}
              className="inline-flex h-11 items-center gap-1.5 text-sm font-medium text-[#0F6E6E] hover:underline"
            >
              <ArrowLeft className="size-3.5" />
              <span>Back to queue</span>
            </button>
          </div>
          <div className="min-h-0 flex-1">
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
                  onRingCustomer={() => void handleRing(false)}
                  onOpenVoiceModal={() => void handleRing(true)}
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
        </div>

        {/* Wide-screen side-by-side Audit Trail */}
        <div className="hidden min-h-0 xl:block">
          {detail ? (
            <ShipmentTimeline awb={detail.awb} events={detail.timeline_events} />
          ) : (
            <div className="flex h-full items-center justify-center bg-white p-6 text-center text-xs text-[#5F6B7C]">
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
