import type { Step } from "@/lib/types";

const STATUS_TEXT: Record<Step["status"], string> = {
  running: "In progress",
  retrying: "Retrying",
  done: "Done",
  error: "Failed",
};

export function StepRail({ steps }: { steps: Step[] }) {
  if (!steps.length) return null;
  return (
    <ol className="rail" aria-label="Agent steps">
      {steps.map((s) => (
        <li key={s.id} className={`rail-step is-${s.status}`}>
          <span className="rail-node" aria-hidden />
          <div className="rail-body">
            <span className="rail-label">
              {s.label}
              <span className="sr-only">: {STATUS_TEXT[s.status]}</span>
            </span>
            {s.status === "retrying" && <span className="rail-meta">Retrying (attempt {s.attempts ?? 2})</span>}
            {s.summary && (s.status === "done" || s.status === "error") && (
              <span className="rail-meta">
                {s.summary}
                {s.durationMs !== undefined && <span className="rail-time"> in {formatMs(s.durationMs)}</span>}
                {s.attempts && s.attempts > 1 ? <span className="rail-time">, {s.attempts} attempts</span> : null}
              </span>
            )}
          </div>
        </li>
      ))}
    </ol>
  );
}

export function formatMs(ms: number): string {
  return ms >= 1000 ? `${(ms / 1000).toFixed(1)}s` : `${Math.round(ms)}ms`;
}
