import type { ChaosMode, SessionView, StreamEvent, UiError } from "./types";

export const API_URL = (process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000").replace(/\/$/, "");
const STALL_TIMEOUT_MS = 45_000;

export class ApiError extends Error {
  constructor(
    public readonly detail: UiError,
    public readonly status: number,
  ) {
    super(detail.message);
  }
}

async function toApiError(res: Response): Promise<ApiError> {
  const body = await res.json().catch(() => ({}));
  const detail = body?.detail;
  if (detail && typeof detail === "object" && "code" in detail) return new ApiError(detail as UiError, res.status);
  return new ApiError(
    {
      code: `http_${res.status}`,
      message: "The support service returned an error. Try again.",
      retryable: res.status >= 500,
    },
    res.status,
  );
}

async function postJson<T>(path: string, body: unknown): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${API_URL}${path}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  } catch {
    throw new ApiError(
      { code: "network", message: "Can't reach the support service. Check your connection.", retryable: true },
      0,
    );
  }
  if (!res.ok) throw await toApiError(res);
  return res.json() as Promise<T>;
}

export async function fetchSession(sessionId: string): Promise<SessionView | null> {
  try {
    const res = await fetch(`${API_URL}/api/session/${sessionId}`);
    return res.ok ? ((await res.json()) as SessionView) : null;
  } catch {
    return null;
  }
}

/** POST + SSE over fetch (EventSource can't POST). A watchdog aborts streams that stall. */
export async function streamChat(
  body: { session_id: string; message: string; chaos: ChaosMode },
  onEvent: (ev: StreamEvent) => void,
): Promise<void> {
  const controller = new AbortController();
  let watchdog = setTimeout(() => controller.abort(), STALL_TIMEOUT_MS);
  const kick = () => {
    clearTimeout(watchdog);
    watchdog = setTimeout(() => controller.abort(), STALL_TIMEOUT_MS);
  };

  try {
    const res = await fetch(`${API_URL}/api/chat`, {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
      body: JSON.stringify(body),
      signal: controller.signal,
    });
    if (!res.ok || !res.body) throw await toApiError(res);

    const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
    let buffer = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      kick();
      buffer += value;
      let boundary: number;
      while ((boundary = buffer.indexOf("\n\n")) >= 0) {
        const raw = buffer.slice(0, boundary);
        buffer = buffer.slice(boundary + 2);
        let event = "message";
        const data: string[] = [];
        for (const line of raw.split("\n")) {
          if (line.startsWith("event:")) event = line.slice(6).trim();
          else if (line.startsWith("data:")) data.push(line.slice(5).trim());
        }
        if (data.length) onEvent({ event, data: JSON.parse(data.join("\n")) } as StreamEvent);
      }
    }
  } catch (err) {
    if (err instanceof ApiError) throw err;
    const aborted = err instanceof DOMException && err.name === "AbortError";
    throw new ApiError(
      aborted
        ? { code: "timeout", message: "The response stalled. Try sending again.", retryable: true }
        : {
            code: "connection_lost",
            message: "The connection dropped mid-answer. Try sending again.",
            retryable: true,
          },
      0,
    );
  } finally {
    clearTimeout(watchdog);
  }
}

export const createVoiceSession = (sessionId: string) =>
  postJson<{ client_secret: string; expires_at: number | null; model: string }>("/api/voice/session", {
    session_id: sessionId,
  });

export interface VoiceToolResponse {
  ok: boolean;
  output: string;
  label: string;
  summary: string;
  duration_ms: number;
  attempts: number;
  cost_usd: number;
  escalation: { ticket_id: string; response_target: string } | null;
}

export const runVoiceTool = (body: {
  session_id: string;
  call_id: string;
  name: string;
  arguments: string;
  chaos: ChaosMode;
}) => postJson<VoiceToolResponse>("/api/voice/tool", body);

export const sendVoiceEvent = (body: {
  session_id: string;
  type: "transcript" | "usage";
  role?: "user" | "assistant";
  text?: string;
  interrupted?: boolean;
  usage?: Record<string, unknown>;
  steps?: unknown[];
}) => postJson<{ ok: boolean; cost_usd: number }>("/api/voice/event", body).catch(() => ({ ok: false, cost_usd: 0 }));
