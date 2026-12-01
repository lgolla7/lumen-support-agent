"use client";

import { useState } from "react";

export function Composer({ busy, onSend }: { busy: boolean; onSend: (text: string) => void }) {
  const [text, setText] = useState("");
  const submit = () => {
    const t = text.trim();
    if (!t || busy) return;
    onSend(t);
    setText("");
  };
  return (
    <div className="composer">
      <label htmlFor="composer-input" className="sr-only">
        Message
      </label>
      <textarea
        id="composer-input"
        rows={1}
        value={text}
        placeholder="Describe the issue, or ask about your bill"
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && !e.shiftKey) {
            e.preventDefault();
            submit();
          }
        }}
        maxLength={2000}
      />
      <button className="btn btn-primary" onClick={submit} disabled={busy || !text.trim()}>
        {busy ? "Working" : "Send"}
      </button>
    </div>
  );
}
