"use client";

import { useEffect, useRef } from "react";
import type { ChatMessage } from "@/lib/types";
import { StepRail } from "./StepRail";

function GuardNote({ m }: { m: ChatMessage }) {
  const g = m.guardrail;

  if (m.escalation) {
    return (
      <div className="note note-escalation" role="status">
        <strong>Handed to a specialist.</strong> Ticket {m.escalation.ticket_id}, reply {m.escalation.response_target}.
        {g && g.action === "escalate" && <span className="note-detail"> {g.reason}</span>}
        {g && (g.unsupported_claims?.length ?? 0) > 0 && (
          <ul className="sources">
            {g.unsupported_claims.map((c) => (
              <li key={c}>Unsupported: {c}</li>
            ))}
          </ul>
        )}
      </div>
    );
  }

  if (!g) return null;

  if (g.action === "unverified") {
    return <div className="note note-warn">This answer couldn&rsquo;t be checked against our policies. Treat it with care.</div>;
  }

  if (g.action === "replace") {
    return <div className="note note-warn">Off-topic reply replaced with a scoped answer.</div>;
  }

    if (g.verdict === "grounded" && g.sources.length) {
    return (
      <details className="note note-ok">
        <summary>
          Checked against {g.sources.length} {g.sources.length === 1 ? "source" : "sources"}
          {g.confidence !== null && <> with {Math.round(g.confidence * 100)}% verifier confidence</>}
        </summary>
        <ul className="sources">
          {g.sources.map((s) => (
            <li key={s.id}>
              {s.title}, {s.section} <span className="score">{s.score.toFixed(2)}</span>
            </li>
          ))}
        </ul>
      </details>
    );
  }

  if (g.verdict === "grounded") {
    return (
      <div className="note note-ok">
        Checked against tool results
        {g.confidence !== null && <> with {Math.round(g.confidence * 100)}% verifier confidence</>}
      </div>
    );
  }

  return null;
}

export function MessageList({ messages, onRetry }: { messages: ChatMessage[]; onRetry: (m: ChatMessage) => void }) {
  const endRef = useRef<HTMLDivElement>(null);
  const last = messages[messages.length - 1];

  useEffect(() => {
    endRef.current?.scrollIntoView({ block: "end" });
  }, [messages.length, last?.text, last?.steps.length]);

  return (
    <div className="messages" aria-live="polite">
      {messages.map((m) =>
        m.role === "user" ? (
          <div key={m.id} className="msg msg-user">
            <p>{m.text}</p>
            {m.channel === "voice" && <span className="channel">Spoken</span>}
          </div>
        ) : (
          <article key={m.id} className={`msg msg-agent phase-${m.phase}`}>
            <StepRail steps={m.steps} />
            {m.text && (
              <p className="agent-text">
                {m.text}
                {m.phase === "interrupted" && <span className="cut"> (interrupted)</span>}
              </p>
            )}
            {(m.phase === "streaming" || m.phase === "verifying") && m.stageLabel && !m.text && (
              <p className="stage">{m.stageLabel}</p>
            )}
            {m.phase === "verifying" && m.text && <p className="stage">Checking answer against sources</p>}
            {m.replaced && <p className="replaced-flag">The first draft failed verification and was replaced.</p>}
            {m.phase === "error" && m.error && (
              <div className="note note-error" role="alert">
                <span>{m.error.message}</span>
                {m.error.retryable && m.retryText && (
                  <button className="btn btn-quiet" onClick={() => onRetry(m)}>
                    Try again
                  </button>
                )}
              </div>
            )}
            <GuardNote m={m} />
            {m.channel === "voice" && <span className="channel">Spoken</span>}
          </article>
        ),
      )}
      <div ref={endRef} />
    </div>
  );
}