/**
 * Browser <-> OpenAI Realtime over WebRTC.
 * - Audio flows peer-to-peer; the backend only mints an ephemeral key.
 * - Function calls are forwarded to our backend so voice uses the same tools and session as chat.
 * - Server VAD handles barge-in; we mirror interruptions in the UI and offer a manual cut-off.
 */
import { createVoiceSession, runVoiceTool, sendVoiceEvent } from "./api";
import type { ChaosMode, Step, UiError } from "./types";
import { TOOL_LABELS } from "./types";

export type VoiceState =
  "idle" | "connecting" | "listening" | "user_speaking" | "thinking" | "agent_speaking" | "error";

export interface VoiceMetrics {
  turnId: string;
  responseId: string;
  speechToAudioMs: number | null;
  usage: Record<string, unknown> | null;
  costUsd: number;
  tools: Array<{ name: string; durationMs: number; ok: boolean }>;
}

export interface VoiceHandlers {
  onState(state: VoiceState): void;
  onStreams(local: MediaStream | null, remote: MediaStream | null): void;
  onUserPartial(text: string): void;
  onUserFinal(turnId: string, text: string): void;
  onAssistantDelta(turnId: string, text: string): void;
  onAssistantDone(turnId: string, text: string): void;
  onInterrupted(turnId: string): void;
  onStep(turnId: string, step: Partial<Step> & { id: string }): void;
  onEscalation(turnId: string, ticket: { ticket_id: string; response_target: string }): void;
  onMetrics(metrics: VoiceMetrics): void;
  onError(error: UiError): void;
}

type RealtimeEvent = { type: string; [key: string]: any }; // eslint-disable-line @typescript-eslint/no-explicit-any

const REALTIME_CALLS_URL = "https://api.openai.com/v1/realtime/calls";
const newId = () => Math.random().toString(36).slice(2, 10);

export class RealtimeVoiceClient {
  private pc: RTCPeerConnection | null = null;
  private dc: RTCDataChannel | null = null;
  private mic: MediaStream | null = null;
  private audio: HTMLAudioElement | null = null;

  private turnId = newId();
  private agentSpeaking = false;
  private assistantText = "";
  private itemTurns = new Map<string, string>();
  private pendingTools = 0;
  private speechStoppedAt: number | null = null;
  private firstAudioAt: number | null = null;
  private turnTools: VoiceMetrics["tools"] = [];
  private turnSteps: Array<Record<string, unknown>> = [];

  constructor(
    private readonly sessionId: string,
    private readonly getChaos: () => ChaosMode,
    private readonly h: VoiceHandlers,
  ) {}

  async start(): Promise<void> {
    this.h.onState("connecting");
    try {
      const { client_secret } = await createVoiceSession(this.sessionId);

      this.mic = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      });
      this.pc = new RTCPeerConnection();
      this.audio = new Audio();
      this.audio.autoplay = true;
      this.pc.ontrack = (e) => {
        if (this.audio) this.audio.srcObject = e.streams[0];
        this.h.onStreams(this.mic, e.streams[0]);
      };
      this.pc.onconnectionstatechange = () => {
        const s = this.pc?.connectionState;
        if (s === "failed" || s === "disconnected") {
          this.h.onError({
            code: "voice_disconnected",
            message: "The voice connection dropped. Start voice again or continue in chat.",
            retryable: true,
          });
          this.stop("error");
        }
      };
      this.mic.getTracks().forEach((t) => this.pc!.addTrack(t, this.mic!));
      this.h.onStreams(this.mic, null);

      this.dc = this.pc.createDataChannel("oai-events");
      this.dc.onmessage = (e) => this.handle(JSON.parse(e.data) as RealtimeEvent);
      this.dc.onopen = () => this.h.onState("listening");

      const offer = await this.pc.createOffer();
      await this.pc.setLocalDescription(offer);
      const res = await fetch(REALTIME_CALLS_URL, {
        method: "POST",
        body: offer.sdp,
        headers: { Authorization: `Bearer ${client_secret}`, "Content-Type": "application/sdp" },
      });
      if (!res.ok) throw new Error(`Realtime handshake failed (${res.status})`);
      await this.pc.setRemoteDescription({ type: "answer", sdp: await res.text() });
    } catch (err) {
      const denied = err instanceof DOMException && err.name === "NotAllowedError";
      const detail = (err as { detail?: UiError }).detail;
      this.h.onError(
        detail ?? {
          code: denied ? "mic_denied" : "voice_unavailable",
          message: denied
            ? "Microphone access is blocked. Allow it in your browser's site settings, then start voice again."
            : "Couldn't connect voice. Try again or continue in chat.",
          retryable: true,
        },
      );
      this.stop("error");
    }
  }

  /** Manual barge-in: stop the agent mid-sentence. */
  interrupt(): void {
    if (!this.agentSpeaking) return;
    this.send({ type: "response.cancel" });
    this.send({ type: "output_audio_buffer.clear" });
    this.markInterrupted();
  }

  stop(finalState: VoiceState = "idle"): void {
    this.dc?.close();
    this.pc?.getSenders().forEach((s) => s.track?.stop());
    this.pc?.close();
    this.mic?.getTracks().forEach((t) => t.stop());
    if (this.audio) this.audio.srcObject = null;
    this.pc = this.dc = this.mic = this.audio = null;
    this.h.onStreams(null, null);
    this.h.onState(finalState);
  }

  private send(event: RealtimeEvent): void {
    if (this.dc?.readyState === "open") this.dc.send(JSON.stringify(event));
  }

  private markInterrupted(): void {
    this.agentSpeaking = false;
    this.h.onInterrupted(this.turnId);
    if (this.assistantText) {
      void sendVoiceEvent({
        session_id: this.sessionId,
        type: "transcript",
        role: "assistant",
        text: this.assistantText,
        interrupted: true,
        steps: this.turnSteps,
      });
      this.assistantText = "";
    }
  }

  private newTurn(): void {
    this.turnId = newId();
    this.assistantText = "";
    this.turnTools = [];
    this.turnSteps = [];
    this.firstAudioAt = null;
  }

  private handle(ev: RealtimeEvent): void {
    switch (ev.type) {
      case "input_audio_buffer.speech_started":
        if (this.agentSpeaking) this.markInterrupted();
        this.newTurn();
        this.itemTurns.set(ev.item_id, this.turnId);
        this.h.onState("user_speaking");
        break;
      case "input_audio_buffer.speech_stopped":
        this.speechStoppedAt = performance.now();
        this.h.onState("thinking");
        break;
      case "conversation.item.input_audio_transcription.delta":
        this.h.onUserPartial(ev.delta ?? "");
        break;
      case "conversation.item.input_audio_transcription.completed": {
        const text = (ev.transcript ?? "").trim();
        this.h.onUserPartial("");
        if (!text) break;
        this.h.onUserFinal(this.itemTurns.get(ev.item_id) ?? this.turnId, text);
        void sendVoiceEvent({ session_id: this.sessionId, type: "transcript", role: "user", text });
        break;
      }
      case "output_audio_buffer.started":
        this.agentSpeaking = true;
        this.firstAudioAt ??= performance.now();
        this.h.onState("agent_speaking");
        break;
      case "output_audio_buffer.stopped":
      case "output_audio_buffer.cleared":
        this.agentSpeaking = false;
        this.h.onState("listening");
        break;
      case "response.output_audio_transcript.delta":
      case "response.audio_transcript.delta":
        this.assistantText += ev.delta ?? "";
        this.h.onAssistantDelta(this.turnId, ev.delta ?? "");
        break;
      case "response.output_audio_transcript.done":
      case "response.audio_transcript.done":
        if (!ev.transcript) break;
        this.h.onAssistantDone(this.turnId, this.assistantText || ev.transcript);
        void sendVoiceEvent({
          session_id: this.sessionId,
          type: "transcript",
          role: "assistant",
          text: this.assistantText || ev.transcript,
          steps: this.turnSteps,
        });
        this.assistantText = "";
        break;
      case "response.function_call_arguments.done":
        void this.runTool(ev.call_id, ev.name, ev.arguments ?? "{}");
        break;
      case "response.done":
        void this.reportUsage(ev.response);
        break;
      case "error":
        // Cancelling an already-finished response is harmless; don't surface it.
        if (String(ev.error?.code ?? "").includes("cancel")) break;
        this.h.onError({ code: "realtime_error", message: ev.error?.message ?? "Voice error.", retryable: true });
        break;
    }
  }

  private async runTool(callId: string, name: string, args: string): Promise<void> {
    const turnId = this.turnId;
    const label = TOOL_LABELS[name] ?? `Running ${name}`;
    this.pendingTools += 1;
    this.h.onStep(turnId, { id: callId, name, label, status: "running" });
    let output: string;
    try {
      const r = await runVoiceTool({
        session_id: this.sessionId,
        call_id: callId,
        name,
        arguments: args,
        chaos: this.getChaos(),
      });
      output = r.output;
      const step = {
        id: callId,
        name,
        label: r.label,
        status: r.ok ? "done" : "error",
        summary: r.summary,
        durationMs: r.duration_ms,
        attempts: r.attempts,
      } as const;
      this.h.onStep(turnId, step);
      this.turnSteps.push({ ...step, duration_ms: r.duration_ms });
      this.turnTools.push({ name, durationMs: r.duration_ms, ok: r.ok });
      if (r.escalation) this.h.onEscalation(turnId, r.escalation);
    } catch (err) {
      const message = (err as { detail?: UiError }).detail?.message ?? "Tool request failed.";
      output = JSON.stringify({ error: { code: "tool_unreachable", message, retryable: true } });
      this.h.onStep(turnId, { id: callId, name, label, status: "error", summary: message });
    }
    this.send({ type: "conversation.item.create", item: { type: "function_call_output", call_id: callId, output } });
    this.pendingTools -= 1;
    if (this.pendingTools === 0) this.send({ type: "response.create" });
  }

  private async reportUsage(response: { id?: string; usage?: Record<string, unknown> } | undefined): Promise<void> {
    const usage = response?.usage ?? null;
    const { cost_usd } = usage
      ? await sendVoiceEvent({ session_id: this.sessionId, type: "usage", usage })
      : { cost_usd: 0 };
    const latency =
      this.speechStoppedAt !== null && this.firstAudioAt !== null && this.firstAudioAt > this.speechStoppedAt
        ? Math.round(this.firstAudioAt - this.speechStoppedAt)
        : null;
    this.h.onMetrics({
      turnId: this.turnId,
      responseId: response?.id ?? newId(),
      speechToAudioMs: latency,
      usage,
      costUsd: cost_usd,
      tools: [...this.turnTools],
    });
  }
}
