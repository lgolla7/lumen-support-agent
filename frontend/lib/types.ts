export type ChaosMode = "off" | "tools" | "llm";
export type Channel = "chat" | "voice";
export type StepStatus = "running" | "retrying" | "done" | "error";

export interface Step {
  id: string;
  name: string;
  label: string;
  status: StepStatus;
  summary?: string;
  durationMs?: number;
  attempts?: number;
}

export interface Source {
  id: string;
  title: string;
  section: string;
  score: number;
}

export interface Guardrail {
  action: "pass" | "escalate" | "replace" | "unverified";
  verdict: string;
  reason: string;
  confidence: number | null;
  top_score: number | null;
  threshold: number | null;
  sources: Source[];
  unsupported_claims: string[];
}

export interface Escalation {
  ticket_id: string;
  priority?: string;
  response_target: string;
  reason?: string;
}

export interface UiError {
  code: string;
  message: string;
  retryable: boolean;
}

export type Phase = "streaming" | "verifying" | "done" | "error" | "interrupted";

export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  channel: Channel;
  text: string;
  steps: Step[];
  phase: Phase;
  stageLabel?: string;
  guardrail?: Guardrail;
  escalation?: Escalation;
  error?: UiError;
  replaced?: boolean;
  retryText?: string;
}

export interface Span {
  name: string;
  kind: string;
  start_ms: number;
  duration_ms: number;
  status: string;
  meta: Record<string, unknown>;
}

export interface LlmCall {
  model: string;
  purpose: string;
  prompt_tokens: number;
  completion_tokens: number;
  cost_usd: number;
  latency_ms: number;
  ttft_ms: number | null;
  prompt_preview: string;
  output_preview: string;
}

export interface TraceRecord {
  id: string;
  mode: Channel;
  label: string;
  started_at: string;
  total_ms: number;
  ttft_ms: number | null;
  spans: Span[];
  llm_calls: LlmCall[];
  totals: { prompt_tokens: number; completion_tokens: number; cost_usd: number };
}

export type StreamEvent =
  | { event: "status"; data: { stage: string; label: string } }
  | { event: "token"; data: { text: string } }
  | { event: "tool_start"; data: { id: string; name: string; label: string; args: Record<string, unknown> } }
  | { event: "tool_retry"; data: { id: string; name: string; attempt: number; message: string } }
  | {
      event: "tool_end";
      data: {
        id: string;
        name: string;
        label: string;
        ok: boolean;
        summary: string;
        duration_ms: number;
        attempts: number;
      };
    }
  | { event: "guardrail"; data: Guardrail }
  | { event: "answer_replaced"; data: { text: string } }
  | { event: "escalation"; data: Escalation }
  | { event: "error"; data: UiError }
  | { event: "trace"; data: TraceRecord }
  | { event: "done"; data: { escalated: boolean } };

export interface StoredStep {
  id: string;
  name: string;
  label: string;
  status: StepStatus;
  summary?: string;
  duration_ms?: number;
  attempts?: number;
}

export interface SessionView {
  session_id: string;
  messages: Array<{
    role: "user" | "assistant";
    channel: Channel;
    text: string;
    steps?: StoredStep[];
    guardrail?: Guardrail;
    escalation?: Escalation | null;
    interrupted?: boolean;
  }>;
  customer: { name: string; tier: string; contract_status: string } | null;
  escalated: boolean;
  ticket_ids: string[];
  traces: TraceRecord[];
  totals: { turns: number; cost_usd: number; tokens: number };
}

export const TOOL_LABELS: Record<string, string> = {
  verify_customer: "Verifying identity and account tier",
  search_policies: "Searching knowledge base",
  issue_refund: "Issuing refund",
  update_account: "Updating account",
  create_escalation_ticket: "Creating escalation ticket",
};
