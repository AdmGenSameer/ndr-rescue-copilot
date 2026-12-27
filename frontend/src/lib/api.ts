import type {
  BrandConfig,
  BrandConfigUpdate,
  ConversationDetail,
  ConversationListResponse,
  CustomerChatReplyResponse,
  CustomerChatState,
  EvalReportData,
  MetricsResponse,
  OpsMessage,
  OpsRetryWriteRequest,
  OpsWritebackRequest,
  SpawnSandboxRequest,
  SpawnSandboxResponse,
  TimelineEvent,
} from "./types";

export class ApiError extends Error {
  readonly status: number;
  readonly detail: string;
  readonly code: string | null;

  constructor(status: number, detail: string, code: string | null = null) {
    super(detail);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
    this.code = code;
  }
}

/** The API sends a string, a `{code, message}` object, or a list of field errors. */
function readErrorDetail(raw: unknown): { detail: string; code: string | null } {
  if (Array.isArray(raw)) {
    const messages = raw.map((item: { loc?: unknown[]; msg?: string }) =>
      [item.loc?.at(-1), item.msg].filter(Boolean).join(": "),
    );
    return { detail: messages.join("; ") || "Invalid request", code: null };
  }
  if (raw && typeof raw === "object") {
    const { code, message } = raw as { code?: string; message?: string };
    return { detail: message ?? "Request failed", code: code ?? null };
  }
  return { detail: String(raw), code: null };
}

export class UnauthorizedError extends ApiError {
  constructor(detail = "Authentication required") {
    super(401, detail);
    this.name = "UnauthorizedError";
  }
}

async function requestJson<T>(url: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers);
  if (init?.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  const res = await fetch(url, {
    ...init,
    headers,
    credentials: "include",
  });

  if (res.status === 401) {
    throw new UnauthorizedError();
  }

  let payload: unknown = null;
  const contentType = res.headers.get("content-type") || "";
  if (contentType.includes("application/json")) {
    payload = await res.json().catch(() => null);
  } else {
    const text = await res.text().catch(() => "");
    payload = text ? { detail: text } : null;
  }

  if (!res.ok) {
    const { detail, code } = readErrorDetail(
      payload && typeof payload === "object" && "detail" in payload
        ? (payload as { detail: unknown }).detail
        : `Request failed with HTTP ${res.status}`,
    );
    throw new ApiError(res.status, detail, code);
  }

  return payload as T;
}

export async function opsLogin(token: string): Promise<{ ok: boolean }> {
  return requestJson<{ ok: boolean }>("/api/auth/login", {
    method: "POST",
    body: JSON.stringify({ token }),
  });
}

export async function getOpsSession(): Promise<{ login_required: boolean }> {
  return requestJson<{ login_required: boolean }>("/api/auth/session");
}

export async function opsLogout(): Promise<{ ok: boolean }> {
  return requestJson<{ ok: boolean }>("/api/auth/logout", {
    method: "POST",
  });
}

export interface ConversationFilters {
  state?: string;
  reason_code?: string;
  language?: string;
  brand?: string;
  channel?: string;
  q?: string;
  include_eval?: boolean;
  limit?: number;
  offset?: number;
  attention?: boolean;
}

export async function listConversations(
  filters: ConversationFilters = {},
): Promise<ConversationListResponse> {
  const params = new URLSearchParams();
  if (filters.state) params.set("state", filters.state);
  if (filters.reason_code) params.set("reason_code", filters.reason_code);
  if (filters.language) params.set("language", filters.language);
  if (filters.brand) params.set("brand", filters.brand);
  if (filters.channel) params.set("channel", filters.channel);
  if (filters.q?.trim()) params.set("q", filters.q.trim());
  if (filters.include_eval !== undefined) {
    params.set("include_eval", String(filters.include_eval));
  }
  if (filters.attention) params.set("attention", "true");
  if (filters.limit !== undefined) params.set("limit", String(filters.limit));
  if (filters.offset !== undefined) params.set("offset", String(filters.offset));

  const qs = params.toString();
  return requestJson<ConversationListResponse>(
    `/api/conversations${qs ? `?${qs}` : ""}`,
  );
}

export async function getConversationDetail(
  conversationId: string,
): Promise<ConversationDetail> {
  return requestJson<ConversationDetail>(
    `/api/conversations/${encodeURIComponent(conversationId)}`,
  );
}

export async function takeoverConversation(
  conversationId: string,
  actor = "ops",
): Promise<{ ok: boolean; conversation_id: string; state: string; taken_over_by: string }> {
  return requestJson(
    `/api/conversations/${encodeURIComponent(conversationId)}/takeover`,
    {
      method: "POST",
      body: JSON.stringify({ actor }),
    },
  );
}

export async function releaseConversation(
  conversationId: string,
): Promise<{ ok: boolean; conversation_id: string; state: string }> {
  return requestJson(
    `/api/conversations/${encodeURIComponent(conversationId)}/release`,
    {
      method: "POST",
    },
  );
}

export async function sendOpsReply(
  conversationId: string,
  text: string,
): Promise<{ ok: boolean; message: OpsMessage }> {
  return requestJson(
    `/api/conversations/${encodeURIComponent(conversationId)}/reply`,
    {
      method: "POST",
      body: JSON.stringify({ text }),
    },
  );
}

export async function submitOpsWriteback(
  conversationId: string,
  payload: OpsWritebackRequest,
): Promise<{
  ok: boolean;
  conversation_id: string;
  state: string;
  final_action: string;
  idempotency_key: string;
  deduped: boolean;
}> {
  return requestJson(
    `/api/conversations/${encodeURIComponent(conversationId)}/writeback`,
    {
      method: "POST",
      body: JSON.stringify(payload),
    },
  );
}

export async function retryOpsUnknownWrite(
  conversationId: string,
  payload: OpsRetryWriteRequest = {},
): Promise<{
  ok: boolean;
  conversation_id: string;
  state: string;
  final_action: string | null;
  idempotency_key: string;
  reconciled: boolean;
  retried: boolean;
}> {
  return requestJson(
    `/api/conversations/${encodeURIComponent(conversationId)}/retry-write`,
    {
      method: "POST",
      body: JSON.stringify(payload),
    },
  );
}

export async function escalateConversationToVoice(
  conversationId: string,
): Promise<{ ok: boolean; conversation_id: string; state: string }> {
  return requestJson(
    `/api/conversations/${encodeURIComponent(conversationId)}/voice-escalate`,
    {
      method: "POST",
    },
  );
}

export async function getShipmentTimeline(
  awb: string,
  tmsKeyHash?: string,
): Promise<{ awb: string; events: TimelineEvent[] }> {
  const params = new URLSearchParams();
  if (tmsKeyHash) params.set("tms_key_hash", tmsKeyHash);
  const qs = params.toString();
  return requestJson(
    `/api/shipments/${encodeURIComponent(awb)}/timeline${qs ? `?${qs}` : ""}`,
  );
}

export async function getMetrics(includeEval = false): Promise<MetricsResponse> {
  return requestJson<MetricsResponse>(
    `/api/metrics?include_eval=${String(includeEval)}`,
  );
}

export async function listBrands(): Promise<BrandConfig[]> {
  return requestJson<BrandConfig[]>("/api/brands");
}

export async function updateBrand(
  brandName: string,
  payload: BrandConfigUpdate,
): Promise<BrandConfig> {
  return requestJson<BrandConfig>(
    `/api/brands/${encodeURIComponent(brandName)}`,
    {
      method: "PUT",
      body: JSON.stringify(payload),
    },
  );
}

export async function getEvalReport(): Promise<EvalReportData | null> {
  try {
    return await requestJson<EvalReportData>("/api/eval-report");
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) {
      return null;
    }
    throw err;
  }
}

export async function spawnSandboxConversation(
  payload: SpawnSandboxRequest = {},
): Promise<SpawnSandboxResponse> {
  return requestJson<SpawnSandboxResponse>("/api/chat/spawn", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function getCustomerChat(
  conversationId: string,
): Promise<CustomerChatState> {
  return requestJson<CustomerChatState>(
    `/api/chat/${encodeURIComponent(conversationId)}`,
  );
}

/** Lets this browser join the waiting call. The pass comes back as a short-lived cookie. */
export async function requestCallPass(conversationId: string): Promise<{ ok: boolean }> {
  return requestJson<{ ok: boolean }>(
    `/api/chat/${encodeURIComponent(conversationId)}/call-pass`,
    { method: "POST" },
  );
}

export async function postCustomerMessage(
  conversationId: string,
  text: string,
): Promise<CustomerChatReplyResponse> {
  return requestJson<CustomerChatReplyResponse>(
    `/api/chat/${encodeURIComponent(conversationId)}/messages`,
    {
      method: "POST",
      body: JSON.stringify({ text }),
    },
  );
}
