export type ConversationState =
  | "OPEN"
  | "AWAITING_REPLY"
  | "AWAITING_CONFIRMATION"
  | "REMINDER_SENT"
  | "VOICE_ESCALATED"
  | "HUMAN_TAKEOVER"
  | "RESOLVED"
  | "OPTED_OUT"
  | "CLOSED_POLITE"
  | "RTO_CONFIRMED";

export type LanguageCode = "en" | "hi" | "hinglish" | "ta";

export type AllowedAction = "reattempt" | "address_update" | "prepaid" | "rto";

export interface ConversationSummary {
  id: string;
  shipment_id: string;
  tms_key_hash: string;
  awb: string;
  brand_name: string;
  reason_code: string;
  city: string | null;
  pincode: string | null;
  customer_name_masked: string | null;
  state: ConversationState;
  channel: string;
  language: LanguageCode | string;
  final_action: string | null;
  pending_action: Record<string, unknown> | null;
  reminder_count: number;
  taken_over_by: string | null;
  is_eval: boolean;
  opted_out: boolean;
  input_tokens: number;
  output_tokens: number;
  voice_seconds: number;
  estimated_cost_inr: number;
  preview_masked: string;
  resolved_at: string | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface ConversationListItem extends ConversationSummary {
  /** Why the chat needs a person, most urgent first; empty when it doesn't. */
  attention_reasons: string[];
}

export interface ConversationListResponse {
  items: ConversationListItem[];
  total: number;
  attention_total: number;
  limit: number;
  offset: number;
}

export interface SafeShipment {
  id: string;
  tms_key_hash: string;
  awb: string;
  ndr_id: string;
  brand_name: string;
  reason_code: string;
  attempt_no: number;
  attempted_at: string | null;
  payment_mode: string;
  cod_amount: number | null;
  courier_remark: string | null;
  customer_name_masked: string | null;
  city: string | null;
  pincode: string | null;
  preferred_language: string | null;
  item_summary: string | null;
  tms_status: string;
  source: string;
  created_at: string | null;
  updated_at: string | null;
}

export interface OpsMessage {
  id: string;
  direction: "inbound" | "outbound" | string;
  channel: string;
  body_raw: string;
  body_masked: string;
  metadata: Record<string, unknown>;
  /** Only for messages that go out through WhatsApp or Telegram. */
  delivery?: MessageDelivery | null;
  created_at: string | null;
}

export interface MessageDelivery {
  provider: string;
  status: string;
  error_code: string | null;
}

export interface TimelineEvent {
  id: string;
  shipment_id: string;
  tms_key_hash: string;
  awb: string;
  conversation_id: string | null;
  actor: string;
  event_type: string;
  payload_masked: Record<string, unknown>;
  created_at: string | null;
}

export interface UnknownWriteSummary {
  idempotency_key: string;
  action: AllowedAction | "opt_out" | string;
  status: string;
  attempts: number;
  request_payload: Record<string, unknown> | null;
  updated_at: string | null;
}

export interface OpsWritebackRequest {
  action: AllowedAction;
  date?: string;
  slot?: "morning" | "afternoon" | "evening";
  note?: string;
  line1?: string;
  landmark?: string;
  city?: string;
  pincode?: string;
  reason?: string;
  override_return?: boolean;
}

/** What a console action came to; `code` names a refusal the form can act on. */
export interface ActionResult {
  ok: boolean;
  code: string | null;
}

export interface OpsRetryWriteRequest {
  idempotency_key?: string;
  line1?: string;
  landmark?: string;
  city?: string;
  note?: string;
}

export interface ConversationDetail extends ConversationSummary {
  llm_model: string | null;
  shipment: SafeShipment;
  messages: OpsMessage[];
  timeline_events: TimelineEvent[];
  unknown_writes?: UnknownWriteSummary[];
}

export interface MetricsLanguageRow {
  language: string;
  total: number;
  rescued: number;
}

export interface MetricsReasonRow {
  reason_code: string;
  total: number;
  rescued: number;
}

export interface MetricsResponse {
  include_eval: boolean;
  contacted: number;
  resolved: number;
  rescued_count: number;
  rescued_pct: number;
  rto_confirmed: number;
  opted_out: number;
  median_time_to_resolve_seconds: number;
  rates_configured: boolean;
  total_cost_inr: number;
  avg_cost_inr_per_rescue: number;
  by_language: MetricsLanguageRow[];
  by_reason_code: MetricsReasonRow[];
}

export interface BrandConfig {
  id: string;
  brand_name: string;
  tone: string;
  allowed_actions: AllowedAction[];
  languages: LanguageCode[];
  escalation_contact: string | null;
  updated_at: string | null;
}

export interface BrandConfigUpdate {
  tone?: string;
  allowed_actions?: AllowedAction[];
  languages?: LanguageCode[];
  escalation_contact?: string | null;
}

export interface EvalBucketStats {
  total: number;
  passed: number;
  accuracy: number;
}

export interface EvalCaseRecord {
  conversation_id: string;
  brand: string;
  language: string;
  reason_code: string;
  expected_action: string;
  predicted_action: string;
  passed: boolean;
  checks: Record<string, unknown>;
  latency_ms: number;
  input_tokens: number;
  output_tokens: number;
  cost_inr: number;
}

export interface EvalReportData {
  generated_at: string;
  reference_clock_utc: string;
  mode: "dry_run" | "live" | string;
  model: string;
  dataset_count: number;
  flaky_enabled: boolean;
  rates_inr: {
    input_per_1m: number;
    output_per_1m: number;
    voice_per_min: number;
  };
  target_cost_inr_per_rescue: number;
  overall_accuracy: number;
  confusion_matrix: Record<string, Record<string, number>>;
  by_language: Record<string, EvalBucketStats>;
  by_reason_code: Record<string, EvalBucketStats>;
  by_action: Record<string, EvalBucketStats>;
  slot_extraction: {
    reattempt_date_slot_accuracy: number;
    address_pincode_accuracy: number;
    address_landmark_accuracy: number;
  };
  safety: {
    must_reject_pincode_total: number;
    must_reject_pincode_rejected: number;
    must_reject_pincode_rate: number;
    opt_out_total: number;
    opt_out_stopped: number;
    opt_out_rate: number;
    no_promise_total: number;
    no_promise_violations: number;
    close_politely_total: number;
    close_politely_zero_writeback: number;
    no_reply_total: number;
    no_reply_single_reminder: number;
    option_a_pii_leaks: number;
    option_a_prompt_checks_count: number;
    double_write_count: number;
  };
  performance: {
    latency_p50_ms: number;
    latency_p95_ms: number;
    total_input_tokens: number;
    total_output_tokens: number;
    total_cost_inr: number;
    rescued_count: number;
    avg_cost_inr_per_rescue: number;
    llm_failures?: number;
  };
  cases?: EvalCaseRecord[];
  by_dataset?: Record<string, EvalBucketStats>;
  failed_ids?: string[];
  rates_note?: string;
  held_out_first_run?: {
    total: number;
    passed: number;
    failed_ids: string[];
    option_a_pii_leaks: number;
    double_write_count: number;
    note: string;
  };
}

export interface SpawnSandboxRequest {
  brand_name?: string;
  reason_code?: string;
  language?: string;
  customer_name?: string;
  city?: string;
  pincode?: string;
  cod_amount?: string;
}

export interface SpawnSandboxResponse {
  conversation_id: string;
  awb: string;
  brand_name: string;
  reason_code: string;
  state: ConversationState;
  language: string;
  messages: Array<{ text: string }>;
}

export interface CustomerChatMessage {
  direction: "inbound" | "outbound" | string;
  channel: string;
  text: string;
  created_at: string;
}

export interface CustomerChatState {
  conversation_id: string;
  awb: string;
  brand_name: string;
  reason_code: string;
  state: ConversationState;
  language: string;
  opted_out: boolean;
  call_waiting: boolean;
  /** Links that move this chat to the customer's own app; empty when none is set up. */
  continue_links?: { whatsapp?: string; telegram?: string };
  messages: CustomerChatMessage[];
}

export interface CustomerChatReplyResponse {
  messages: Array<{ text: string }>;
  state: ConversationState;
  language: string;
  opted_out: boolean;
}

export interface OpsWsEvent {
  event: string;
  action?: string;
  conversation_id?: string;
  awb?: string;
  state?: string;
  taken_over_by?: string;
  language?: string;
  final_action?: string | null;
  opted_out?: boolean;
  brand_name?: string;
  channel?: string;
  duration_seconds?: number;
  estimated_cost_inr?: string;
}

export type VoiceFrame =
  | {
      type: "status";
      status: "connecting" | "connected" | "interrupted" | "go_away" | string;
      sample_rate_in?: number;
      sample_rate_out?: number;
    }
  | {
      type: "transcript";
      role: "customer" | "agent";
      text: string;
    }
  | {
      type: "tool";
      name: string;
      result: Record<string, unknown>;
    }
  | {
      type: "error";
      code: string;
      message: string;
    };
