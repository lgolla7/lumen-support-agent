"use client";

import { useEffect, useRef } from "react";

const BARS = 48;

/** Agent audio rises above the line, the caller's audio falls below it. */
export function Waveform({ local, remote }: { local: MediaStream | null; remote: MediaStream | null }) {
  const canvasRef = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const g = canvas.getContext("2d");
    if (!g) return;

    const ctx = new AudioContext();
    const analyser = (stream: MediaStream | null) => {
      if (!stream || stream.getAudioTracks().length === 0) return null;
      const node = ctx.createAnalyser();
      node.fftSize = 256;
      node.smoothingTimeConstant = 0.78;
      ctx.createMediaStreamSource(stream).connect(node); // not routed to speakers
      return node;
    };
    const you = analyser(local);
    const agent = analyser(remote);
    const bins = new Uint8Array(128);
    let raf = 0;

    const levels = (node: AnalyserNode | null): number[] => {
      if (!node) return new Array(BARS).fill(0);
      node.getByteFrequencyData(bins);
      const usable = 80; // voice lives in the lower bins
      return Array.from({ length: BARS }, (_, i) => {
        const a = Math.floor((i / BARS) * usable);
        const b = Math.max(a + 1, Math.floor(((i + 1) / BARS) * usable));
        let sum = 0;
        for (let k = a; k < b; k++) sum += bins[k];
        return sum / (b - a) / 255;
      });
    };

    const draw = () => {
      const dpr = window.devicePixelRatio || 1;
      const { width, height } = canvas.getBoundingClientRect();
      if (canvas.width !== Math.round(width * dpr)) {
        canvas.width = Math.round(width * dpr);
        canvas.height = Math.round(height * dpr);
      }
      const css = getComputedStyle(canvas);
      g.setTransform(dpr, 0, 0, dpr, 0, 0);
      g.clearRect(0, 0, width, height);
      const mid = height / 2;
      const gap = 3;
      const w = (width - gap * (BARS - 1)) / BARS;
      g.fillStyle = css.getPropertyValue("--line").trim() || "#ccc";
      g.fillRect(0, mid - 0.5, width, 1);

      const top = levels(agent);
      const bottom = levels(you);
      g.fillStyle = css.getPropertyValue("--wave-agent").trim() || "#a86a0c";
      top.forEach((v, i) => {
        const h = Math.max(1.5, v * (mid - 4));
        g.fillRect(i * (w + gap), mid - h - 1, w, h);
      });
      g.fillStyle = css.getPropertyValue("--wave-you").trim() || "#0b6e77";
      bottom.forEach((v, i) => {
        const h = Math.max(1.5, v * (mid - 4));
        g.fillRect(i * (w + gap), mid + 1, w, h);
      });
      raf = requestAnimationFrame(draw);
    };
    draw();
    return () => {
      cancelAnimationFrame(raf);
      void ctx.close();
    };
  }, [local, remote]);

  return <canvas ref={canvasRef} className="waveform" aria-hidden />;
}
