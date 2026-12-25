import { PhoneCall, Search, ShieldOff, UserCheck } from "lucide-react";
import type { ConversationFilters } from "../lib/api";
import {
  CONVERSATION_STATES,
  LANGUAGE_LABELS,
  REASON_CODES,
  formatInr,
  formatTimeOnly,
  getStateBadgeClasses,
} from "../lib/format";
import type { BrandConfig, ConversationSummary } from "../lib/types";

interface ConversationListProps {
  items: ConversationSummary[];
  total: number;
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
  selectedId,
  onSelect,
  filters,
  onFiltersChange,
  brands,
  loading,
}: ConversationListProps) {
  const updateFilter = <K extends keyof ConversationFilters>(
    key: K,
    value: ConversationFilters[K],
  ) => {
    onFiltersChange({
      ...filters,
      [key]: value || undefined,
    });
  };

  return (
    <div className="flex h-full flex-col overflow-hidden rounded-xl border border-[#E9ECEF] bg-white shadow-2xs">
      {/* Filter Controls */}
      <div className="space-y-2.5 border-b border-[#E9ECEF] bg-slate-50/70 p-3.5">
        <div className="flex items-center justify-between">
          <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-600">
            Conversations ({total})
          </h3>
          {(filters.state ||
            filters.reason_code ||
            filters.language ||
            filters.brand ||
            filters.channel ||
            filters.q) && (
            <button
              type="button"
              onClick={() =>
                onFiltersChange({
                  include_eval: filters.include_eval,
                })
              }
              className="text-xs font-medium text-slate-600 underline hover:text-slate-900"
            >
              Reset filters
            </button>
          )}
        </div>

        <div className="relative">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-400" />
          <input
            type="search"
            value={filters.q ?? ""}
            onChange={(e) => updateFilter("q", e.target.value)}
            placeholder="Search AWB (e.g. DLVR...)"
            className="w-full rounded-lg border border-slate-200 bg-white py-1.5 pl-8 pr-2.5 text-xs text-slate-900 placeholder:text-slate-400 focus:border-slate-900 focus:outline-none"
          />
        </div>

        <div className="grid grid-cols-2 gap-2">
          <select
            aria-label="Filter by state"
            value={filters.state ?? ""}
            onChange={(e) => updateFilter("state", e.target.value)}
            className="rounded-lg border border-slate-200 bg-white px-2 py-1.5 text-xs text-slate-700 focus:border-slate-900 focus:outline-none"
          >
            <option value="">All States</option>
            {CONVERSATION_STATES.map((st) => (
              <option key={st} value={st}>
                {st}
              </option>
            ))}
          </select>

          <select
            aria-label="Filter by reason code"
            value={filters.reason_code ?? ""}
            onChange={(e) => updateFilter("reason_code", e.target.value)}
            className="rounded-lg border border-slate-200 bg-white px-2 py-1.5 text-xs text-slate-700 focus:border-slate-900 focus:outline-none"
          >
            <option value="">All Reasons</option>
            {REASON_CODES.map((rc) => (
              <option key={rc} value={rc}>
                {rc}
              </option>
            ))}
          </select>

          <select
            aria-label="Filter by language"
            value={filters.language ?? ""}
            onChange={(e) => updateFilter("language", e.target.value)}
            className="rounded-lg border border-slate-200 bg-white px-2 py-1.5 text-xs text-slate-700 focus:border-slate-900 focus:outline-none"
          >
            <option value="">All Languages</option>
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
            className="rounded-lg border border-slate-200 bg-white px-2 py-1.5 text-xs text-slate-700 focus:border-slate-900 focus:outline-none"
          >
            <option value="">All Brands</option>
            {brands.map((b) => (
              <option key={b.id} value={b.brand_name}>
                {b.brand_name}
              </option>
            ))}
          </select>
        </div>

        <select
          aria-label="Filter by channel"
          value={filters.channel ?? ""}
          onChange={(e) => updateFilter("channel", e.target.value)}
          className="w-full rounded-lg border border-slate-200 bg-white px-2 py-1.5 text-xs text-slate-700 focus:border-slate-900 focus:outline-none"
        >
          <option value="">All Channels</option>
          <option value="whatsapp_web">whatsapp_web</option>
          <option value="voice">voice</option>
          <option value="eval">eval</option>
        </select>
      </div>

      {/* Scrollable List */}
      <div className="flex-1 divide-y divide-slate-100 overflow-y-auto">
        {loading && items.length === 0 ? (
          <div className="p-6 text-center text-xs text-slate-500">
            Loading conversations…
          </div>
        ) : items.length === 0 ? (
          <div className="p-6 text-center text-xs text-slate-500">
            No conversations match the selected filters.
          </div>
        ) : (
          items.map((item) => {
            const isSelected = item.id === selectedId;
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => onSelect(item.id)}
                className={`w-full px-3.5 py-3 text-left transition hover:bg-slate-50 ${
                  isSelected
                    ? "border-l-4 border-l-slate-900 bg-slate-50/90"
                    : "border-l-4 border-l-transparent"
                }`}
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0">
                    <div className="flex items-center gap-1.5">
                      <span className="truncate font-mono text-xs font-semibold text-slate-900">
                        {item.awb}
                      </span>
                      {item.is_eval && (
                        <span className="rounded bg-slate-200 px-1.5 py-0.5 text-[10px] font-semibold uppercase text-slate-700">
                          eval
                        </span>
                      )}
                    </div>
                    <div className="mt-0.5 truncate text-xs text-slate-600">
                      {item.brand_name} · {item.city || "Unknown city"}
                    </div>
                  </div>
                  <div className="shrink-0 text-right">
                    <span className="text-[11px] text-slate-400 tabular-nums">
                      {formatTimeOnly(item.updated_at || item.created_at)}
                    </span>
                    <div className="mt-0.5 text-[11px] font-medium text-slate-600 tabular-nums">
                      {formatInr(item.estimated_cost_inr, 2)}
                    </div>
                  </div>
                </div>

                <div className="mt-2 flex flex-wrap items-center gap-1.5">
                  <span
                    className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10px] font-semibold ${getStateBadgeClasses(
                      item.state,
                    )}`}
                  >
                    {item.state === "VOICE_ESCALATED" && (
                      <PhoneCall className="h-2.5 w-2.5" />
                    )}
                    {item.state === "OPTED_OUT" && <ShieldOff className="h-2.5 w-2.5" />}
                    {item.state === "HUMAN_TAKEOVER" && (
                      <UserCheck className="h-2.5 w-2.5" />
                    )}
                    <span>{item.state}</span>
                  </span>

                  <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-medium uppercase text-slate-700">
                    {item.language}
                  </span>

                  <span className="truncate rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-medium text-slate-600">
                    {item.reason_code}
                  </span>
                </div>

                {item.preview_masked && (
                  <p className="mt-1.5 line-clamp-2 text-xs text-slate-500">
                    {item.preview_masked}
                  </p>
                )}
              </button>
            );
          })
        )}
      </div>
    </div>
  );
}
