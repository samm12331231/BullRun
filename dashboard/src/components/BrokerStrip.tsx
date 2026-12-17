"use client";
import { useEffect, useState } from "react";
type Snapshot = {
  data_health: "LIVE" | "OFFLINE" | "STALE";
  mode: "PAPER" | "DRY_RUN" | "LIVE";
  session: string;
  quote_age: number | null;
  equity?: number;
  daily_pnl?: number;
  greeks?: Record<string, number>;
};
const base = process.env.NEXT_PUBLIC_BULLRUN_API;
export default function BrokerStrip() {
  const [state, set] = useState<Snapshot | null>(null);
  const [message, note] = useState("");
  useEffect(() => {
    if (!base) return;
    let active = true;
    async function refresh() {
      try {
        const response = await fetch(base + "/api/portfolio", {
          cache: "no-store",
          signal: AbortSignal.timeout(8000),
        });
        if (!response.ok) throw Error();
        const snapshot = await response.json();
        if (active) set(snapshot);
      } catch {
        if (active) set(null);
      }
    }
    refresh();
    const timer = setInterval(refresh, 15000);
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, []);
  if (!base) return null;
  async function halt() {
    try {
      const response = await fetch(base + "/api/kill?paused=true", {
        method: "POST",
        credentials: "same-origin",
        signal: AbortSignal.timeout(5000),
      });
      if (!response.ok || !(await response.json()).paused) throw Error();
      note("Entries paused");
    } catch {
      note("Pause unconfirmed · check authenticated gateway");
    }
  }
  return (
    <div className="broker">
      <b>
        Broker · {state?.data_health === "LIVE" ? state.mode : "DATA STALE"}
      </b>
      <span>
        {state?.session ?? "Offline"} ·{" "}
        {state?.quote_age == null
          ? "No quote"
          : Math.round(state.quote_age) + "s"}
      </span>
      {state?.data_health === "LIVE" && (
        <>
          <span>NLV {state.equity?.toFixed(2)}</span>
          <span>Day {state.daily_pnl?.toFixed(2)}</span>
          {Object.entries(state.greeks ?? {}).map(([k, v]) => (
            <span key={k}>
              {k} {v.toFixed(2)}
            </span>
          ))}
        </>
      )}
      <span role="status">{message}</span>
      <button className="kill" onClick={halt}>
        Pause broker entries
      </button>
    </div>
  );
}
