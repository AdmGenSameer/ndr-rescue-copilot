import { useEffect, useRef, useState } from "react";
import { AlertTriangle, ChevronLeft, ChevronRight, Search, SlidersHorizontal, X } from "lucide-react";
import type { ConversationFilters } from "../lib/api";
import {
  ATTENTION_LABELS,
  CHANNEL_LABELS,
  CONVERSATION_STATES,
  LANGUAGE_LABELS,
  REASON_CODES,
  REASON_LABELS,
  STATE_LABELS,
  formatLabel,
  formatQueueTime,
  getStateDotColor,
} from "../lib/format";
import type { BrandConfig, ConversationListItem } from "../lib/types";

interface ConversationListProps {
  items: ConversationListItem[];
  total: number;
  attentionTotal: number;
  selectedId: string | null;
  onSelect: (id: string) => void;
  filters: ConversationFilters;
  onFiltersChange: (next: ConversationFilters) => void;
  brands: BrandConfig[];
  loading: boolean;
}

export function ConversationList({
  items,
  total,
  attentionTotal,
  selectedId,
  onSelect,
  filters,
  onFiltersChange,
  brands,
  loading,
}: ConversationListProps) {
  const [filtersOpen, setFiltersOpen] = useState(false);
  const rowsRef = useRef<HTMLDivElement>(null);

  const pageSize = filters.limit ?? 50;
  const offset = filters.offset ?? 0;
  const attentionOnly = Boolean(filters.attention);

  useEffect(() => {
    rowsRef.current?.scrollTo({ top: 0 });
  }, [offset]);

  const activeFilterCount = [
    filters.state,
    filters.reason_code,
    filters.language,
    filters.brand,
    filters.channel,
  ].filter(Boolean).length;

  const hasAnyFilter = activeFilterCount > 0 || Boolean(filters.q);

  const updateFilter = <K extends keyof ConversationFilters>(
    key: K,
    value: ConversationFilters[K],
  ) => {
    onFiltersChange({
      ...filters,
      offset: 0,
      [key]: value || undefined,
    });
  };

  const resetFilters = () => {
    onFiltersChange({
      include_eval: filters.include_eval,
      attention: filters.attention,
      limit: filters.limit,
    });
  };

  const pagerClass =
    "inline-flex size-8 items-center justify-center rounded-md border border-[#E5E7EB] bg-white text-[#14181F] hover:bg-[#F6F7F8] disabled:opacity-40";
  const selectClass =
    "w-full rounded-md border border-[#E5E7EB] bg-white px-2.5 py-2 text-[13px] text-[#14181F] focus:border-[#0F6E6E] focus:outline-none";

  return (
    <div className="flex h-full min-h-0 flex-col bg-white">
      {/* Search and filters */}
      <div className="border-b border-[#E5E7EB] px-4 py-3">
        <div className="flex items-center justify-between gap-2">
          <span className="text-sm font-medium text-[#14181F] tabular-nums">
            Queue <span className="font-normal text-[#5F6B7C]">({total})</span>
          </span>

          <div className="flex items-center gap-1.5">
            {hasAnyFilter && (
              <button
                type="button"
                onClick={resetFilters}
                className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs text-[#5A6577] hover:bg-[#F6F7F8] hover:text-[#14181F]"
              >
                <X className="size-3" />
                <span>Clear</span>
              </button>
            )}
            <button
              type="button"
              aria-expanded={filtersOpen}
              onClick={() => setFiltersOpen((prev) => !prev)}
              className={`inline-flex items-center gap-1.5 rounded-md border px-2 py-1 text-xs font-medium transition-colors ${
                filtersOpen || activeFilterCount > 0
                  ? "border-[#0F6E6E] bg-[#EEF6F6] text-[#0F6E6E]"
                  : "border-[#E5E7EB] bg-white text-[#5A6577] hover:bg-[#F6F7F8] hover:text-[#14181F]"
              }`}
            >
              <SlidersHorizontal className="size-3.5" />
              <span>Filters</span>
              {activeFilterCount > 0 && (
                <span className="rounded bg-[#0F6E6E] px-1 text-[11px] font-semibold text-white tabular-nums">
                  {activeFilterCount}
                </span>
              )}
            </button>
          </div>
        </div>

        <div className="mt-2.5 grid grid-cols-2 gap-1 rounded-md bg-[#F6F7F8] p-1">
          {[
            { label: "All chats", attention: false },
            { label: "Needs attention", attention: true },
          ].map((view) => (
            <button
              key={view.label}
              type="button"
              aria-pressed={attentionOnly === view.attention}
              onClick={() => updateFilter("attention", view.attention)}
              className={`inline-flex items-center justify-center gap-1.5 rounded px-2 py-1.5 text-[13px] font-medium ${
                attentionOnly === view.attention
                  ? "bg-white text-[#14181F] shadow-sm"
                  : "text-[#5A6577] hover:text-[#14181F]"
              }`}
            >
              <span>{view.label}</span>
              {view.attention && attentionTotal > 0 && (
                <span className="rounded-full bg-[#B45309] px-1.5 text-[11px] font-semibold text-white tabular-nums">
                  {attentionTotal}
                </span>
              )}
            </button>
          ))}
        </div>

        <div className="relative mt-2.5">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-[#5F6B7C]" />
          <input
            type="search"
            value={filters.q ?? ""}
            onChange={(e) => updateFilter("q", e.target.value)}
            aria-label="Search by AWB"
            placeholder="Search by AWB"
            className="w-full rounded-md border border-rule-strong bg-white h-10 pl-8 pr-2.5 text-base sm:h-9 sm:text-[13px] text-[#14181F] placeholder:text-[#5F6B7C] focus:border-[#0F6E6E] focus:bg-white focus:outline-none"
          />
        </div>

        {filtersOpen && (
          <div className="mt-2.5 grid grid-cols-2 gap-2 pt-1">
            <select
              aria-label="Filter by state"
              value={filters.state ?? ""}
              onChange={(e) => updateFilter("state", e.target.value)}
              className={selectClass}
            >
              <option value="">All states</option>
              {CONVERSATION_STATES.map((st) => (
                <option key={st} value={st}>
                  {formatLabel(STATE_LABELS, st)}
                </option>
              ))}
            </select>

            <select
              aria-label="Filter by reason"
              value={filters.reason_code ?? ""}
              onChange={(e) => updateFilter("reason_code", e.target.value)}
              className={selectClass}
            >
              <option value="">All reasons</option>
              {REASON_CODES.map((rc) => (
                <option key={rc} value={rc}>
                  {formatLabel(REASON_LABELS, rc)}
                </option>
              ))}
            </select>

            <select
              aria-label="Filter by language"
              value={filters.language ?? ""}
              onChange={(e) => updateFilter("language", e.target.value)}
              className={selectClass}
            >
              <option value="">All languages</option>
              {Object.entries(LANGUAGE_LABELS).map(([code, label]) => (
                <option key={code} value={code}>
                  {label}
                </option>
              ))}
            </select>

            <select
              aria-label="Filter by brand"
              value={filters.brand ?? ""}
              onChange={(e) => updateFilter("brand", e.target.value)}
              className={selectClass}
            >
              <option value="">All brands</option>
              {brands.map((b) => (
                <option key={b.id} value={b.brand_name}>
                  {b.brand_name}
                </option>
              ))}
            </select>

            <select
              aria-label="Filter by channel"
              value={filters.channel ?? ""}
              onChange={(e) => updateFilter("channel", e.target.value)}
              className={`${selectClass} col-span-2`}
            >
              <option value="">All channels</option>
              <option value="whatsapp_web">{CHANNEL_LABELS.whatsapp_web}</option>
              <option value="voice_live">{CHANNEL_LABELS.voice_live}</option>
              <option value="eval">{CHANNEL_LABELS.eval}</option>
            </select>
          </div>
        )}
      </div>

      {/* Scrollable Queue Rows */}
      <div ref={rowsRef} className="flex-1 divide-y divide-rule overflow-y-auto overscroll-contain">
        {loading && items.length === 0 ? (
          <div className="space-y-3 p-4">
            {[0, 1, 2].map((n) => (
              <div key={n} className="space-y-2 py-1">
                <div className="h-3.5 w-32 animate-pulse rounded bg-[#ECEEF0]" />
                <div className="h-3 w-48 animate-pulse rounded bg-[#F1F3F5]" />
                <div className="h-3 w-full animate-pulse rounded bg-[#F6F7F8]" />
              </div>
            ))}
          </div>
        ) : items.length === 0 ? (
          <div className="px-6 py-12 text-center">
            <p className="text-sm font-medium text-[#14181F]">
              {hasAnyFilter
                ? "No matching conversations"
                : attentionOnly
                  ? "Nothing needs attention"
                  : "No conversations yet"}
            </p>
            <p className="mt-1 text-xs text-[#5A6577] text-pretty">
              {hasAnyFilter
                ? "Try clearing your filters to see all shipments."
                : attentionOnly
                  ? "The agent is handling every open chat."
                  : "New NDR events from polling or the customer demo appear here."}
            </p>
            {hasAnyFilter && (
              <button
                type="button"
                onClick={resetFilters}
                className="mt-3 rounded-md border border-[#E5E7EB] px-3 py-1.5 text-xs font-medium text-[#14181F] hover:bg-[#F6F7F8]"
              >
                Reset filters
              </button>
            )}
          </div>
        ) : (
          items.map((item) => {
            const isSelected = item.id === selectedId;
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => onSelect(item.id)}
                aria-current={isSelected ? "true" : undefined}
                className={`block w-full border-l-[3px] py-3 pr-4 pl-[13px] text-left ${
                  isSelected
                    ? "border-l-accent bg-accent-soft"
                    : "border-l-transparent hover:bg-rail"
                }`}
              >
                <span className="flex items-baseline justify-between gap-2">
                  <span className="flex min-w-0 items-center gap-1.5">
                    <span className="truncate font-mono text-sm font-medium text-ink">
                      {item.awb}
                    </span>
                    {item.is_eval && (
                      <span className="rounded bg-rule px-1.5 py-0.5 text-[11px] font-medium text-ink-muted">
                        Eval
                      </span>
                    )}
                  </span>
                  <span className="shrink-0 text-xs text-ink-muted tabular-nums">
                    {formatQueueTime(item.updated_at || item.created_at)}
                  </span>
                </span>

                <span className="mt-1 flex items-baseline justify-between gap-2 text-[13px]">
                  <span className="truncate text-ink">
                    {item.brand_name}
                    <span className="ml-2 text-ink-muted">
                      {formatLabel(REASON_LABELS, item.reason_code)}
                    </span>
                  </span>
                  <span className="shrink-0 text-xs text-ink-muted">
                    {formatLabel(LANGUAGE_LABELS, item.language)}
                  </span>
                </span>

                {item.attention_reasons.length > 0 ? (
                  // The reason already tells the state, for example "With the desk".
                  <span className="mt-1 flex items-start gap-1.5 text-[13px] font-medium text-[#92400E]">
                    <AlertTriangle aria-hidden="true" className="mt-[3px] size-3.5 shrink-0" />
                    {item.attention_reasons
                      .map((reason) => formatLabel(ATTENTION_LABELS, reason))
                      .join(", ")}
                  </span>
                ) : (
                  <span className="mt-1 flex items-center gap-1.5 text-[13px] text-ink-muted">
                    <span
                      aria-hidden="true"
                      className={`size-2 shrink-0 rounded-full ${getStateDotColor(item.state)}`}
                    />
                    {formatLabel(STATE_LABELS, item.state)}
                  </span>
                )}
              </button>
            );
          })
        )}
      </div>

      {total > pageSize && (
        <nav
          aria-label="Queue pages"
          className="flex items-center justify-between gap-2 border-t border-[#E5E7EB] px-4 py-2"
        >
          <span className="text-xs text-[#5A6577] tabular-nums">
            {Math.min(offset + 1, total)}–{Math.min(offset + pageSize, total)} of {total}
          </span>
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              aria-label="Previous page"
              disabled={offset === 0}
              onClick={() =>
                onFiltersChange({ ...filters, offset: Math.max(0, offset - pageSize) })
              }
              className={pagerClass}
            >
              <ChevronLeft className="size-4" />
            </button>
            <button
              type="button"
              aria-label="Next page"
              disabled={offset + pageSize >= total}
              onClick={() => onFiltersChange({ ...filters, offset: offset + pageSize })}
              className={pagerClass}
            >
              <ChevronRight className="size-4" />
            </button>
          </div>
        </nav>
      )}
    </div>
  );
}
