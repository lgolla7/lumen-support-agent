"use client";

import { useMemo, useState } from "react";
import type { TraceRecord } from "@/lib/types";
import { formatMs } from "./StepRail";

const usd = (v: number) => (v < 0.01 ? `$${v.toFixed(5)}` : `$${v.toFixed(3)}`);

function Waterfall({ trace }: { trace: TraceRecord }) {
  const spans = trace.spans.filter((s) => s.kind !== "turn");
  const total = Math.max(trace.total_ms, 1);
  if (!spans.length) return <p className="muted">No spans recorded.</p>;
  return (
    <ol className="waterfall">
      {spans.map((s, i) => (
        <li key={i} className={`wf-row kind-${s.kind} ${s.status === "error" ? "is-error" : ""}`}>
          <span className="wf-name">{s.name}</span>
          <span className="wf-track">
            <span
              className="wf-bar"
              style={{
                left: `${(s.start_ms / total) * 100}%`,
                width: `${Math.max((s.duration_ms / total) * 100, 0.8)}%`,
              }}
            />
          </span>
          <span className="wf-ms">{formatMs(s.duration_ms)}</span>
        </li>
      ))}
    </ol>
  );
}

interface Props {
  open: boolean;
  traces: TraceRecord[];
  totals: { cost: number; tokens: number; turns: number };
  onClose: () => void;
}

export function ObservabilityDrawer({ open, traces, totals, onClose }: Props) {
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const selected = useMemo(() => traces.find((t) => t.id === selectedId) ?? traces[0], [traces, selectedId]);

  return (
    <aside className={`drawer ${open ? "is-open" : ""}`} aria-label="Traces and metrics" aria-hidden={!open}>
      <header className="drawer-head">
        <h2>Traces</h2>
        <button className="btn btn-quiet" onClick={onClose}>
          Close
        </button>
      </header>

      <dl className="totals">
        <div>
          <dt>Session cost</dt>
          <dd>{usd(totals.cost)}</dd>
        </div>
        <div>
          <dt>Tokens</dt>
          <dd>{totals.tokens.toLocaleString()}</dd>
        </div>
        <div>
          <dt>Turns</dt>
          <dd>{totals.turns}</dd>
        </div>
      </dl>

      {traces.length === 0 ? (
        <p className="muted drawer-empty">
          Send a message to see its trace: every model call, tool call and guardrail check, timed.
        </p>
      ) : (
        <>
          <label className="trace-pick">
            <span>Turn</span>
            <select value={selected?.id} onChange={(e) => setSelectedId(e.target.value)}>
              {traces.map((t) => (
                <option key={t.id} value={t.id}>
                  {t.mode === "voice" ? "Voice: " : ""}
                  {t.label || t.id} ({formatMs(t.total_ms)})
                </option>
              ))}
            </select>
          </label>

          {selected && (
            <div className="trace">
              <dl className="metrics">
                <div>
                  <dt>{selected.mode === "voice" ? "Speech end to audio" : "End to end"}</dt>
                  <dd>{formatMs(selected.total_ms)}</dd>
                </div>
                {selected.ttft_ms !== null && (
                  <div>
                    <dt>First token</dt>
                    <dd>{formatMs(selected.ttft_ms)}</dd>
                  </div>
                )}
                <div>
                  <dt>Tokens in / out</dt>
                  <dd>
                    {selected.totals.prompt_tokens.toLocaleString()} /{" "}
                    {selected.totals.completion_tokens.toLocaleString()}
                  </dd>
                </div>
                <div>
                  <dt>Estimated cost</dt>
                  <dd>{usd(selected.totals.cost_usd)}</dd>
                </div>
              </dl>

              <h3>Timeline</h3>
              <Waterfall trace={selected} />

              {selected.llm_calls.length > 0 && (
                <>
                  <h3>Model calls</h3>
                  <ul className="calls">
                    {selected.llm_calls.map((c, i) => (
                      <li key={i}>
                        <details>
                          <summary>
                            <span>{c.purpose}</span>
                            <span className="call-meta">
                              {c.model}, {c.prompt_tokens + c.completion_tokens} tok, {formatMs(c.latency_ms)}
                            </span>
                          </summary>
                          <p className="call-cap">Prompt (system + latest messages)</p>
                          <pre>{c.prompt_preview}</pre>
                          <p className="call-cap">Output</p>
                          <pre>{c.output_preview}</pre>
                        </details>
                      </li>
                    ))}
                  </ul>
                </>
              )}
            </div>
          )}
        </>
      )}
    </aside>
  );
}
