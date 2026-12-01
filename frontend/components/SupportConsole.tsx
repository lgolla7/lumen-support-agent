"use client";

import { useCallback, useEffect, useReducer, useRef, useState } from "react";
import { ApiError, fetchSession, streamChat } from "@/lib/api";
import { reducer } from "@/lib/conversation";
import { RealtimeVoiceClient, type VoiceMetrics, type VoiceState } from "@/lib/realtime";
import type { ChaosMode, ChatMessage, SessionView, TraceRecord, UiError } from "@/lib/types";
import { Composer } from "./Composer";
import { EmptyState } from "./EmptyState";
import { MessageList } from "./MessageList";
import { ObservabilityDrawer } from "./ObservabilityDrawer";
import { VoiceDock } from "./VoiceDock";

const SESSION_KEY = "lumen.session";
const newSessionId = () => crypto.randomUUID().replace(/-/g, "");
const uid = () => Math.random().toString(36).slice(2, 10);

function voiceTrace(m: VoiceMetrics): TraceRecord {
  let cursor = 0;
  const spans = m.tools.map((t) => {
    const span = {
      name: `tool.${t.name}`,
      kind: "tool",
      start_ms: cursor,
      duration_ms: t.durationMs,
      status: t.ok ? "ok" : "error",
      meta: {},
    };
    cursor += t.durationMs;
    return span;
  });
  const u = (m.usage ?? {}) as { input_tokens?: number; output_tokens?: number };
  const total = Math.max(m.speechToAudioMs ?? 0, cursor);
  return {
    id: m.responseId,
    mode: "voice",
    label: m.tools.length ? `Voice turn with ${m.tools.map((t) => t.name).join(", ")}` : "Voice turn",
    started_at: new Date().toISOString(),
    total_ms: total,
    ttft_ms: null,
    spans,
    llm_calls: [],
    totals: { prompt_tokens: u.input_tokens ?? 0, completion_tokens: u.output_tokens ?? 0, cost_usd: m.costUsd },
  };
}

export function SupportConsole() {
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [messages, dispatch] = useReducer(reducer, []);
  const [traces, setTraces] = useState<TraceRecord[]>([]);
  const [totals, setTotals] = useState({ cost: 0, tokens: 0, turns: 0 });
  const [customer, setCustomer] = useState<SessionView["customer"]>(null);
  const [busy, setBusy] = useState(false);
  const [mode, setMode] = useState<"chat" | "voice">("chat");
  const [chaos, setChaos] = useState<ChaosMode>("off");
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [banner, setBanner] = useState<UiError | null>(null);

  const [voiceState, setVoiceState] = useState<VoiceState>("idle");
  const [streams, setStreams] = useState<{ local: MediaStream | null; remote: MediaStream | null }>({
    local: null,
    remote: null,
  });
  const [partial, setPartial] = useState("");
  const voiceRef = useRef<RealtimeVoiceClient | null>(null);
  const chaosRef = useRef(chaos);
  chaosRef.current = chaos;

  const refreshSession = useCallback(async (id: string, hydrate: boolean) => {
    const view = await fetchSession(id);
    if (!view) return;
    if (hydrate) {
      dispatch({ type: "hydrate", view });
      setTraces([...view.traces].reverse());
    }
    setCustomer(view.customer);
    setTotals({ cost: view.totals.cost_usd, tokens: view.totals.tokens, turns: view.totals.turns });
  }, []);

  useEffect(() => {
    const id = localStorage.getItem(SESSION_KEY) ?? newSessionId();
    localStorage.setItem(SESSION_KEY, id);
    setSessionId(id);
    void refreshSession(id, true);
  }, [refreshSession]);

  const send = useCallback(
    async (text: string) => {
      if (!sessionId || busy) return;
      setBusy(true);
      setBanner(null);
      const assistantId = uid();
      dispatch({ type: "chatUser", id: uid(), text });
      dispatch({ type: "chatAssistant", id: assistantId, retryText: text });
      try {
        await streamChat({ session_id: sessionId, message: text, chaos }, (ev) => {
          if (ev.event === "trace") setTraces((prev) => [ev.data, ...prev].slice(0, 30));
          else dispatch({ type: "chatEvent", id: assistantId, event: ev });
        });
      } catch (err) {
        const detail =
          err instanceof ApiError
            ? err.detail
            : { code: "unknown", message: "Something went wrong. Try again.", retryable: true };
        dispatch({ type: "chatFail", id: assistantId, error: detail });
      } finally {
        setBusy(false);
        void refreshSession(sessionId, false);
      }
    },
    [sessionId, busy, chaos, refreshSession],
  );

  const retry = useCallback(
    (m: ChatMessage) => {
      if (!m.retryText) return;
      dispatch({ type: "removeTurn", assistantId: m.id });
      void send(m.retryText);
    },
    [send],
  );

  const stopVoice = useCallback(() => {
    voiceRef.current?.stop();
    voiceRef.current = null;
    setPartial("");
  }, []);

  const startVoice = useCallback(() => {
    if (!sessionId || voiceRef.current) return;
    setBanner(null);
    const client = new RealtimeVoiceClient(sessionId, () => chaosRef.current, {
      onState: setVoiceState,
      onStreams: (local, remote) => setStreams({ local, remote }),
      onUserPartial: (t) => setPartial((p) => (t ? p + t : "")),
      onUserFinal: (turnId, text) => dispatch({ type: "voiceUser", turnId, text }),
      onAssistantDelta: (turnId, text) => dispatch({ type: "voiceDelta", turnId, text }),
      onAssistantDone: (turnId, text) => dispatch({ type: "voiceDone", turnId, text }),
      onInterrupted: (turnId) => dispatch({ type: "voiceInterrupted", turnId }),
      onStep: (turnId, step) => dispatch({ type: "voiceStep", turnId, step }),
      onEscalation: (turnId, t) => dispatch({ type: "voiceEscalation", turnId, escalation: t }),
      onMetrics: (m) => {
        if (m.usage || m.tools.length) setTraces((prev) => [voiceTrace(m), ...prev].slice(0, 30));
        void refreshSession(sessionId, false);
      },
      onError: (e) => {
        setBanner(e);
        voiceRef.current = null;
      },
    });
    voiceRef.current = client;
    void client.start();
  }, [sessionId, refreshSession]);

  useEffect(() => () => voiceRef.current?.stop(), []);

  const switchMode = (next: "chat" | "voice") => {
    if (next === mode) return;
    if (next === "chat") stopVoice();
    setMode(next);
  };

  const newConversation = () => {
    stopVoice();
    const id = newSessionId();
    localStorage.setItem(SESSION_KEY, id);
    setSessionId(id);
    dispatch({ type: "reset" });
    setTraces([]);
    setTotals({ cost: 0, tokens: 0, turns: 0 });
    setCustomer(null);
    setBanner(null);
  };

  return (
    <div className={`shell ${drawerOpen ? "drawer-open" : ""}`}>
      <header className="topbar">
        <div className="brand">
          <span className="brand-mark" aria-hidden />
          <span className="brand-name">Lumen Fiber</span>
          <span className="brand-sub">Support</span>
        </div>

        <div className="segmented" role="tablist" aria-label="Conversation mode">
          {(["chat", "voice"] as const).map((m) => (
            <button
              key={m}
              role="tab"
              aria-selected={mode === m}
              className={mode === m ? "is-active" : ""}
              onClick={() => switchMode(m)}
            >
              {m === "chat" ? "Chat" : "Voice"}
            </button>
          ))}
        </div>

        <div className="topbar-tools">
          {customer && (
            <span className="customer-chip" title="Verified customer">
              {customer.name}, {customer.tier}
            </span>
          )}
          <label className="chaos">
            <span>Simulate</span>
            <select value={chaos} onChange={(e) => setChaos(e.target.value as ChaosMode)}>
              <option value="off">No failures</option>
              <option value="tools">Tool failures</option>
              <option value="llm">Model rate limit</option>
            </select>
          </label>
          <button className="btn btn-quiet" onClick={newConversation}>
            New conversation
          </button>
          <button className="btn" aria-expanded={drawerOpen} onClick={() => setDrawerOpen((o) => !o)}>
            Traces
          </button>
        </div>
      </header>

      <main className="stage-area">
        <div className="conversation">
          {banner && (
            <div className="note note-error banner" role="alert">
              <span>{banner.message}</span>
              <button className="btn btn-quiet" onClick={() => setBanner(null)}>
                Dismiss
              </button>
            </div>
          )}
          {messages.length === 0 ? (
            <EmptyState onPick={(t) => void send(t)} />
          ) : (
            <MessageList messages={messages} onRetry={retry} />
          )}
        </div>

        <div className="dock">
          {mode === "chat" ? (
            <Composer busy={busy} onSend={(t) => void send(t)} />
          ) : (
            <VoiceDock
              state={voiceState}
              local={streams.local}
              remote={streams.remote}
              partial={partial}
              onStart={startVoice}
              onStop={stopVoice}
              onInterrupt={() => voiceRef.current?.interrupt()}
            />
          )}
        </div>
      </main>

      <ObservabilityDrawer open={drawerOpen} traces={traces} totals={totals} onClose={() => setDrawerOpen(false)} />
    </div>
  );
}
