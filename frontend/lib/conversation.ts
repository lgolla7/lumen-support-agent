/** One transcript for both channels. Chat streams and voice events reduce into the same list. */
import type { ChatMessage, Escalation, SessionView, Step, StreamEvent, UiError } from "./types";

export type Action =
  | { type: "reset" }
  | { type: "hydrate"; view: SessionView }
  | { type: "chatUser"; id: string; text: string }
  | { type: "chatAssistant"; id: string; retryText: string }
  | { type: "chatEvent"; id: string; event: StreamEvent }
  | { type: "chatFail"; id: string; error: UiError }
  | { type: "removeTurn"; assistantId: string }
  | { type: "voiceUser"; turnId: string; text: string }
  | { type: "voiceDelta"; turnId: string; text: string }
  | { type: "voiceDone"; turnId: string; text: string }
  | { type: "voiceInterrupted"; turnId: string }
  | { type: "voiceStep"; turnId: string; step: Partial<Step> & { id: string } }
  | { type: "voiceEscalation"; turnId: string; escalation: Escalation };

const assistant = (id: string, channel: ChatMessage["channel"], extra: Partial<ChatMessage> = {}): ChatMessage => ({
  id,
  role: "assistant",
  channel,
  text: "",
  steps: [],
  phase: "streaming",
  ...extra,
});

const update = (list: ChatMessage[], id: string, fn: (m: ChatMessage) => ChatMessage) =>
  list.map((m) => (m.id === id ? fn(m) : m));

function upsertStep(steps: Step[], step: Partial<Step> & { id: string }): Step[] {
  const i = steps.findIndex((s) => s.id === step.id);
  if (i === -1) return [...steps, { name: "", label: "", status: "running", ...step }];
  return steps.map((s, j) => (j === i ? { ...s, ...step } : s));
}

function applyStreamEvent(m: ChatMessage, ev: StreamEvent): ChatMessage {
  switch (ev.event) {
    case "status":
      return { ...m, stageLabel: ev.data.label, phase: ev.data.stage === "verifying" ? "verifying" : m.phase };
    case "token":
      return { ...m, text: m.text + ev.data.text };
    case "tool_start":
      return {
        ...m,
        stageLabel: ev.data.label,
        steps: upsertStep(m.steps, { id: ev.data.id, name: ev.data.name, label: ev.data.label, status: "running" }),
      };
    case "tool_retry":
      return { ...m, steps: upsertStep(m.steps, { id: ev.data.id, status: "retrying", attempts: ev.data.attempt }) };
    case "tool_end":
      return {
        ...m,
        steps: upsertStep(m.steps, {
          id: ev.data.id,
          name: ev.data.name,
          label: ev.data.label,
          status: ev.data.ok ? "done" : "error",
          summary: ev.data.summary,
          durationMs: ev.data.duration_ms,
          attempts: ev.data.attempts,
        }),
      };
    case "answer_replaced":
      return { ...m, text: ev.data.text, replaced: m.text.trim().length > 0 && m.text.trim() !== ev.data.text.trim() };
    case "guardrail":
      return { ...m, guardrail: ev.data };
    case "escalation":
      return { ...m, escalation: ev.data };
    case "error":
      return { ...m, phase: "error", error: ev.data };
    case "done":
      return { ...m, phase: m.phase === "error" ? "error" : "done", stageLabel: undefined };
    default:
      return m;
  }
}

export function reducer(state: ChatMessage[], action: Action): ChatMessage[] {
  switch (action.type) {
    case "reset":
      return [];
    case "hydrate":
      return action.view.messages.map((m, i) => ({
        id: `h${i}`,
        role: m.role,
        channel: m.channel,
        text: m.text,
        phase: m.interrupted ? "interrupted" : "done",
        guardrail: m.guardrail,
        escalation: m.escalation ?? undefined,
        steps: (m.steps ?? []).map((s) => ({
          id: s.id,
          name: s.name,
          label: s.label,
          status: s.status,
          summary: s.summary,
          durationMs: s.duration_ms,
          attempts: s.attempts,
        })),
      }));
    case "chatUser":
      return [...state, { id: action.id, role: "user", channel: "chat", text: action.text, steps: [], phase: "done" }];
    case "chatAssistant":
      return [...state, assistant(action.id, "chat", { retryText: action.retryText, stageLabel: "Thinking" })];
    case "chatEvent":
      return update(state, action.id, (m) => applyStreamEvent(m, action.event));
    case "chatFail":
      return update(state, action.id, (m) => ({ ...m, phase: "error", error: action.error, stageLabel: undefined }));
    case "removeTurn": {
      const i = state.findIndex((m) => m.id === action.assistantId);
      if (i === -1) return state;
      const start = i > 0 && state[i - 1].role === "user" ? i - 1 : i;
      return [...state.slice(0, start), ...state.slice(i + 1)];
    }
    case "voiceUser": {
      const id = `${action.turnId}-u`;
      if (state.some((m) => m.id === id)) return update(state, id, (m) => ({ ...m, text: action.text }));
      const msg: ChatMessage = { id, role: "user", channel: "voice", text: action.text, steps: [], phase: "done" };
      // Transcription can land after the agent starts answering; keep the user line first.
      const replyIndex = state.findIndex((m) => m.id === `${action.turnId}-a`);
      return replyIndex === -1 ? [...state, msg] : [...state.slice(0, replyIndex), msg, ...state.slice(replyIndex)];
    }
    case "voiceDelta": {
      const id = `${action.turnId}-a`;
      if (!state.some((m) => m.id === id)) return [...state, assistant(id, "voice", { text: action.text })];
      return update(state, id, (m) => ({ ...m, text: m.text + action.text }));
    }
    case "voiceDone":
      return update(state, `${action.turnId}-a`, (m) => ({
        ...m,
        text: action.text || m.text,
        phase: m.phase === "interrupted" ? "interrupted" : "done",
      }));
    case "voiceInterrupted":
      return update(state, `${action.turnId}-a`, (m) => ({ ...m, phase: "interrupted" }));
    case "voiceStep": {
      const id = `${action.turnId}-a`;
      const base = state.some((m) => m.id === id) ? state : [...state, assistant(id, "voice")];
      return update(base, id, (m) => ({ ...m, steps: upsertStep(m.steps, action.step) }));
    }
    case "voiceEscalation":
      return update(state, `${action.turnId}-a`, (m) => ({ ...m, escalation: action.escalation }));
    default:
      return state;
  }
}
