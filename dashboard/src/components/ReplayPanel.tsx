"use client";

import { useState } from "react";

const api = process.env.NEXT_PUBLIC_API_URL || "";
type Case = {
  scenario: string;
  verdict: string;
  gates: string[];
  audit_hash: string;
  debrief: string;
};

export default function ReplayPanel({
  recordedCases,
}: {
  recordedCases?: Case[];
}) {
  const [cases, setCases] = useState<Case[]>([]);
  const [selected, setSelected] = useState("");
  const [message, setMessage] = useState("");
  const [loading, setLoading] = useState(false);

  async function load() {
    setLoading(true);
    setCases([]);
    setMessage("");
    if (recordedCases) {
      setCases(recordedCases);
      setSelected(
        recordedCases.find((entry) => entry.verdict === "REJECT")?.audit_hash ??
          recordedCases[0]?.audit_hash ??
          "",
      );
      if (!recordedCases.length) setMessage("No replay results are available.");
      setLoading(false);
      return;
    }
    try {
      const response = await fetch(api + "/api/replay", {
        signal: AbortSignal.timeout(8000),
      });
      if (!response.ok) throw new Error("Replay unavailable");
      const body = await response.json();
      const results: Case[] = Array.isArray(body) ? body : body.examples;
      if (!results.length) setMessage("No replay results are available.");
      setCases(results);
    } catch {
      setMessage("Could not load replay. Check your connection and try again.");
    } finally {
      setLoading(false);
    }
  }

  function speak(text: string) {
    if (!window.speechSynthesis) {
      setMessage("Voice playback is unavailable in this browser.");
      return;
    }
    speechSynthesis.cancel();
    speechSynthesis.speak(new SpeechSynthesisUtterance(text));
  }

  const active = cases.find((entry) => entry.audit_hash === selected);

  if (recordedCases)
    return (
      <section className="order-replay" aria-label="Order replay">
        <h2 className="text-xl font-semibold">Order replay</h2>
        <p className="mt-2 text-sm leading-6 text-slate-400">
          Recorded cases. Running a replay sends no orders.
        </p>
        <button className="replay-control" onClick={load}>
          Run risk replay
        </button>
        <p role="status">{message}</p>
        {active && (
          <div className="mt-6 space-y-4 border-t border-white/10 pt-5">
            <label className="block text-sm text-slate-300">
              Scenario
              <select
                className="replay-control"
                value={selected}
                onChange={(e) => {
                  window.speechSynthesis?.cancel();
                  setSelected(e.target.value);
                }}
              >
                {cases.map((entry) => (
                  <option key={entry.audit_hash} value={entry.audit_hash}>
                    {entry.scenario}
                  </option>
                ))}
              </select>
            </label>
            <h3
              className={
                active.verdict === "REJECT" ? "font-semibold" : "font-semibold"
              }
            >
              {active.verdict === "REJECT"
                ? "Order blocked"
                : "Risk checks passed"}
            </h3>
            {active.gates.length > 0 && (
              <ul className="flex flex-wrap gap-2">
                {active.gates.map((gate) => (
                  <li key={gate} className="replay-control">
                    {gate}
                  </li>
                ))}
              </ul>
            )}
            <p className="text-sm leading-6 text-slate-300">{active.debrief}</p>
            <div className="flex flex-wrap gap-2">
              <button
                className="replay-control"
                onClick={() => speak(active.debrief)}
              >
                Listen
              </button>
              <button
                className="replay-control"
                onClick={() => window.speechSynthesis?.cancel()}
              >
                Stop voice
              </button>
            </div>
            <details key={active.audit_hash} className="replay-control">
              <summary className="cursor-pointer text-sm">Audit proof</summary>
              <code className="mt-2 block break-all text-xs text-slate-300">
                {active.audit_hash}
              </code>
            </details>
          </div>
        )}
      </section>
    );

  return (
    <section className="card space-y-3 p-4">
      <h3 className="text-sm font-bold">Risk gate replay</h3>
      <p>Load recorded offline cases and their audit hashes.</p>
      <button
        type="button"
        className="replay-control"
        disabled={loading}
        onClick={load}
      >
        {loading ? "Loading replay…" : "Load red-team replay"}
      </button>
      <p role="status">{message}</p>
      {cases.map((entry) => (
        <article key={entry.audit_hash} className="replay-control">
          <h4 className="font-semibold">
            {entry.scenario} · {entry.verdict}
          </h4>
          <p>{entry.debrief}</p>
          <code className="break-all">{entry.audit_hash}</code>
          <div className="flex gap-3">
            <button
              type="button"
              className="replay-control"
              onClick={() => speak(entry.debrief)}
            >
              Listen
            </button>
            <button
              type="button"
              className="replay-control"
              onClick={() => window.speechSynthesis?.cancel()}
            >
              Stop voice
            </button>
          </div>
        </article>
      ))}
    </section>
  );
}
