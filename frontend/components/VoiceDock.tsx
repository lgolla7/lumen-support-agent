"use client";

import type { VoiceState } from "@/lib/realtime";
import { Waveform } from "./Waveform";

const STATE_TEXT: Record<VoiceState, string> = {
  idle: "Voice is off",
  connecting: "Connecting",
  listening: "Listening",
  user_speaking: "You're speaking",
  thinking: "Working on it",
  agent_speaking: "Lumen is speaking. Talk over it to interrupt.",
  error: "Voice stopped",
};

interface Props {
  state: VoiceState;
  local: MediaStream | null;
  remote: MediaStream | null;
  partial: string;
  onStart: () => void;
  onStop: () => void;
  onInterrupt: () => void;
}

export function VoiceDock({ state, local, remote, partial, onStart, onStop, onInterrupt }: Props) {
  const live = state !== "idle" && state !== "error";
  return (
    <section className={`voice-dock state-${state}`} aria-label="Voice conversation">
      <div className="voice-wave">
        <span className="wave-label wave-label-agent">Lumen</span>
        <Waveform local={local} remote={remote} />
        <span className="wave-label wave-label-you">You</span>
      </div>
      <div className="voice-bar">
        <p className="voice-state" role="status">
          <span className="voice-dot" aria-hidden />
          {STATE_TEXT[state]}
        </p>
        {partial && <p className="voice-partial">&ldquo;{partial}&rdquo;</p>}
        <div className="voice-actions">
          {live && (
            <button className="btn" onClick={onInterrupt} disabled={state !== "agent_speaking"}>
              Interrupt
            </button>
          )}
          {live ? (
            <button className="btn btn-danger" onClick={onStop}>
              End voice
            </button>
          ) : (
            <button className="btn btn-primary" onClick={onStart}>
              Start voice
            </button>
          )}
        </div>
      </div>
    </section>
  );
}
