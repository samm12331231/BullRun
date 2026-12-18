"use client";
import { Panel } from "@/components/ui/panel";
import { DataGrid, type ColumnDef } from "@/components/ui/data-grid";
import { Blotter, BlotterGrid, type BlotterRow } from "@/components/ui/blotter";
import {
  FeedHealth,
  FeedHealthItem,
  FeedAge,
  type FeedDescriptor,
} from "@/components/ui/feed-health";
import { createRowStore } from "@/lib/row-store";
import ReplayPanel from "@/components/ReplayPanel";
import BrokerStrip from "@/components/BrokerStrip";
import cases from "@/data/replay-results.json";
import { useEffect, useMemo, useRef, useState } from "react";
import { CandlestickSeries, createChart, ColorType } from "lightweight-charts";
import {
  ResponsiveContainer,
  LineChart,
  Line,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  ReferenceLine,
  AreaChart,
  Area,
} from "recharts";
import {
  Activity,
  Play,
  Pause,
  SkipForward,
  RotateCcw,
  ShieldCheck,
  ChartCandlestick,
  ChartNoAxesCombined,
  OctagonX,
  X,
  Volume2,
  LockKeyhole,
  ArrowUpRight,
} from "lucide-react";
import * as Dialog from "@radix-ui/react-dialog";
import { Tabs, TabsList, TabsTrigger, TabsContent } from "@/components/ui/tabs";

type Bar = {
  time: string;
  open: number;
  close: number;
  low: number;
  high: number;
};
type Leg = {
  strike: number;
  delta: number;
  theta: number;
  vega: number;
  gamma: number;
  bid: number;
  ask: number;
  type: string;
  iv: number;
};
type Trade = {
  entry: string;
  exit?: string;
  structure: string;
  expiry: string;
  net_debit: number;
  quantity: number;
  fill_price: number;
  mid: number;
  quote_age: number;
  slippage: number;
  exit_reason?: string;
  exit_fill?: number;
  pnl?: number;
  long_leg: Leg;
  short_leg: Leg;
  current_price: number;
  inputs: Record<string, number | boolean>;
  conviction_breakdown: Record<string, number>;
  conviction_score: number;
  gates: {
    name: string;
    actual: number;
    threshold: number | number[];
    status: string;
  }[];
  thesis: string;
  total_risk_proposed: number;
};
type EventRow = {
  sequence: number;
  date: string;
  event: string;
  hash: string;
  previous_hash: string;
  trade: number;
  record: Trade;
};
type Point = Record<string, number | string>;
type Replay = { SPY: Bar[]; BTC: Bar[]; events: EventRow[]; curves: Point[][] };
type Stats = {
  return_pct: number;
  final_equity: number;
  sharpe: number;
  sortino: number;
  max_drawdown_pct: number;
  trade_count?: number;
  profit_factor?: number;
};
type Results = {
  equity_curve: {
    date: string;
    equity: number;
    spy: number;
    random: number;
    drawdown: number;
  }[];
  summary: {
    start: string;
    end: string;
    sessions: number;
    strategy: Stats & {
      exit_reason_counts: Record<string, number>;
      win_rate_by_conviction: Record<
        string,
        { count: number; win_rate: number | null }
      >;
    };
    spy: Stats;
    random_entry: Stats;
  };
};
const fmt = (x: number, d = 2) =>
  x.toLocaleString("en-US", {
    minimumFractionDigits: d,
    maximumFractionDigits: d,
  });
const signed = (x: number) => (x > 0 ? "+" : "") + fmt(x);
const tint = (n: number) => (n < 0 ? "red" : n > 0 ? "green" : "");
const label = (s: string) => s.replaceAll("_", " ").toLowerCase();
const colors = ["#5ab88b", "#a1a1aa", "#d4d4d8"];
const axis = { fontSize: 10, fill: "#8291a6", fontFamily: "monospace" };
const tip = {
  background: "#181818",
  border: "1px solid #353535",
  fontSize: 11,
  borderRadius: 6,
};
function Candles({ bars }: { bars: Bar[] }) {
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!box.current) return;
    const chart = createChart(box.current, {
      autoSize: true,
      layout: {
        background: { type: ColorType.Solid, color: "#141414" },
        textColor: "#a1a1aa",
        fontFamily: "monospace",
        fontSize: 10,
      },
      grid: {
        vertLines: { color: "#202020" },
        horzLines: { color: "#242424" },
      },
      timeScale: { borderColor: "#303030", rightOffset: 3 },
      rightPriceScale: { borderColor: "#303030" },
      handleScroll: { vertTouchDrag: false },
    });
    const c = chart.addSeries(CandlestickSeries, {
      upColor: colors[0],
      downColor: "#fa7182",
      borderVisible: false,
      wickUpColor: colors[0],
      wickDownColor: "#fa7182",
    });
    c.setData(bars);
    chart.timeScale().fitContent();
    return () => chart.remove();
  }, [bars]);
  return <div className="candles" ref={box} />;
}
function Gates({ trade }: { trade: Trade }) {
  type Gate = Trade["gates"][number];
  const store = useMemo(() => {
    const store = createRowStore<Gate>({ getRowId: (gate) => gate.name });
    store.applyDeltas({ upsert: trade.gates });
    return store;
  }, [trade.gates]);
  const columns: ColumnDef<Gate>[] = [
    { key: "name", header: "Control", width: 149, accessor: (g) => g.name },
    {
      key: "actual",
      header: "Actual",
      width: 72,
      accessor: (g) => Number(g.actual.toFixed(4)),
      cell: ({ value }) => <span className="numeric">{String(value)}</span>,
    },
    {
      key: "limit",
      header: "Limit",
      width: 72,
      accessor: (g) =>
        Array.isArray(g.threshold)
          ? g.threshold.join("–")
          : Number(g.threshold.toFixed(4)),
      cell: ({ value }) => <span className="numeric">{String(value)}</span>,
    },
    { key: "status", header: "Result", width: 56, accessor: (g) => g.status },
  ];
  return (
    <div style={{ height: (trade.gates.length + 1) * 26 + 3 }}>
      <DataGrid
        store={store}
        columns={columns}
        rowHeight={26}
        label="Risk matrix"
        selectionMode="none"
      />
    </div>
  );
}

type LedgerRow = BlotterRow & { event: EventRow };
function TradeLedger({
  rows,
  open,
}: {
  rows: EventRow[];
  open: (event: EventRow) => void;
}) {
  const store = useMemo(() => {
    const store = createRowStore<LedgerRow>({
      getRowId: (row) => row.id,
      lane: "ordered",
    });
    store.applyDeltas({
      upsert: rows.map((event) => ({
        id: String(event.sequence),
        symbol: "SPY",
        time: Date.parse(event.record.entry),
        side: "buy",
        quantity: event.record.quantity,
        price: event.record.fill_price,
        status: event.record.exit_reason ?? "OPEN",
        event,
      })),
    });
    return store;
  }, [rows]);
  const columns: ColumnDef<LedgerRow>[] = [
    {
      key: "date",
      header: "Entry",
      width: 106,
      accessor: (r) => r.event.record.entry,
      cell: ({ value }) => <time>{String(value)}</time>,
    },
    {
      key: "structure",
      header: "Strategy",
      width: 166,
      accessor: (r) => r.event.record.structure,
    },
    {
      key: "qty",
      header: "Qty",
      width: 58,
      accessor: (r) => r.quantity,
      cell: ({ value }) => <span className="numeric">{String(value)}</span>,
    },
    {
      key: "mid",
      header: "Mid",
      width: 75,
      accessor: (r) => fmt(r.event.record.mid),
      cell: ({ value }) => <span className="numeric">{String(value)}</span>,
    },
    {
      key: "fill",
      header: "Fill",
      width: 75,
      accessor: (r) => fmt(r.event.record.fill_price),
      cell: ({ value }) => <span className="numeric">{String(value)}</span>,
    },
    { key: "exit", header: "Exit", width: 100, accessor: (r) => r.status },
    {
      key: "pnl",
      header: "P&L",
      width: 90,
      accessor: (r) => r.event.record.pnl,
      cell: ({ row }) => (
        <span className={"numeric " + tint(row.event.record.pnl ?? 0)}>
          {row.event.record.pnl == null ? "—" : signed(row.event.record.pnl)}
        </span>
      ),
    },
    {
      key: "audit",
      header: "Audit",
      width: 110,
      accessor: (r) => r.event.hash,
      cell: ({ row }) => (
        <button
          aria-label={"Audit " + row.id}
          className="numeric"
          onClick={() => open(row.event)}
        >
          {row.event.hash.slice(0, 8)}
        </button>
      ),
    },
  ];
  return (
    <Panel className="ledger" kind="ledger" aria-label="Trade ledger">
      <h2>
        Trade ledger <small>SPY · simulated fills</small>
      </h2>
      <Blotter store={store} style={{ height: 252 }}>
        <BlotterGrid
          columns={columns}
          selectionColumn={false}
          selectionMode="none"
          rowHeight={30}
        />
      </Blotter>
    </Panel>
  );
}

function Drawer({ e, close }: { e: EventRow; close: () => void }) {
  const t = e.record;
  return (
    <Dialog.Root
      open
      onOpenChange={(v) => {
        if (!v) close();
      }}
    >
      <Dialog.Portal>
        <Dialog.Overlay className="overlay" />
        <Dialog.Content className="drawer">
          <Dialog.Title>Audit record · #{e.trade + 1}</Dialog.Title>
          <Dialog.Close aria-label="Close audit">
            <X size={18} />
          </Dialog.Close>
          <Dialog.Description>
            {e.date} · {t.structure} · {e.event}
          </Dialog.Description>
          <h3>Order evidence</h3>
          <p>
            Quote age {t.quote_age}s · Mid {fmt(t.mid, 3)} · Entry{" "}
            {fmt(t.fill_price)} · Slippage {signed(t.slippage)} · Exit{" "}
            {t.exit_fill ?? "pending"} · {t.exit_reason ?? "Open"}
          </p>
          <h3>SHA-256 · #{e.sequence}</h3>
          <code>{e.hash}</code>
          <p>Previous hash</p>
          <code>{e.previous_hash}</code>
          {[t.inputs, t.conviction_breakdown].map((set, i) => (
            <div key={i}>
              <h3>{i ? "Conviction breakdown" : "Signal inputs"}</h3>
              {Object.entries(set).map(([k, v]) => (
                <div className="pair" key={k}>
                  <span>{label(k)}</span>
                  <b>{typeof v === "number" ? fmt(v) : String(v)}</b>
                </div>
              ))}
            </div>
          ))}
          <h3>Risk matrix</h3>
          <Gates trade={t} />
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
function Curves({
  points,
  names,
  keys,
  x,
  breakeven,
}: {
  points: Point[];
  names: string[];
  keys: string[];
  x: string;
  breakeven?: number;
}) {
  const [hidden, set] = useState<string[]>([]);
  return (
    <>
      <div className="legend">
        {keys.map((k, i) => (
          <button
            key={k}
            aria-pressed={!hidden.includes(k)}
            style={{ color: colors[i] }}
            onClick={() =>
              set(
                hidden.includes(k)
                  ? hidden.filter((a) => a !== k)
                  : [...hidden, k],
              )
            }
          >
            ● {names[i]}
          </button>
        ))}
      </div>
      <div className="plot">
        <ResponsiveContainer width="100%" height="100%" minWidth={1}>
          <LineChart
            data={points}
            margin={{ top: 8, right: 22, bottom: 0, left: 0 }}
          >
            <CartesianGrid vertical={false} stroke="#252525" />
            <XAxis
              dataKey={x}
              tick={axis}
              minTickGap={45}
              type={breakeven ? "number" : "category"}
              domain={["dataMin", "dataMax"]}
            />
            <YAxis tick={axis} width={57} domain={["auto", "auto"]} />
            <Tooltip contentStyle={tip} />
            {breakeven && (
              <ReferenceLine
                x={breakeven}
                stroke="#8998aa"
                strokeDasharray="3 4"
              />
            )}
            {breakeven && <ReferenceLine y={0} stroke="#526176" />}
            {keys.map((k, i) => (
              <Line
                key={k}
                dataKey={k}
                name={names[i]}
                stroke={colors[i]}
                dot={false}
                hide={hidden.includes(k)}
                strokeWidth={1.7}
                isAnimationActive={false}
              />
            ))}
          </LineChart>
        </ResponsiveContainer>
      </div>
    </>
  );
}
type NewsReport = {
  source:string; model:string; start:string; end:string; scored_sessions:number; balanced_accuracy:number;
  date_precision:string; edge_vs_original:number; edge_vs_word_count:number;
  methods:Record<string,{return_pct:number;sharpe:number|null;max_drawdown_pct:number;trade_count:number;win_rate:number|null;break_even_hit_rate:number|null;net_expectancy:number|null}>;
  equity_curve:Point[];
  scores:{date:string;training_end:string;headline_count:number;score:number;probability_up:number;lexicon:number;forward_return:number}[];
  prior_research:{eligible:number;abstained:number;stress:{runs:number;loss_fraction:number;p95_drawdown:number};calibration:Record<string,{count:number;win_rate:number|null;break_even_hit_rate:number|null}>};
};
function NewsResearch(){
  const [report,setReport]=useState<NewsReport|null>(null);
  const [failed,setFailed]=useState(false);
  useEffect(()=>{fetch("/news_research.json").then(r=>{if(!r.ok)throw Error();return r.json()}).then(setReport).catch(()=>setFailed(true))},[]);
  if(!report)return <section><h2>News research</h2><p>{failed?"Research report unavailable":"Loading historical experiment…"}</p></section>;
  const pct=(v:number|null)=>v===null?"—":fmt(v*100)+"%";
  return <div className="stack">
    <section><h2>News signal research <small>Historical experiment · {report.start} to {report.end}</small></h2>
      <p>{report.model} · {report.scored_sessions} scored sessions · {pct(report.balanced_accuracy)} balanced direction accuracy. {report.date_precision}. <a href={report.source} target="_blank" rel="noreferrer" className="link">Source archive</a></p>
      <div className="scroll"><table><thead><tr>{["Strategy","Return","Sharpe","Drawdown","Trades","Win rate","Break-even","Net P&L/trade"].map(x=><th key={x}>{x}</th>)}</tr></thead><tbody>{Object.entries(report.methods).map(([k,v])=><tr key={k}><td>{k.replaceAll("_"," ")}</td><td className={tint(v.return_pct)}>{signed(v.return_pct)}%</td><td>{v.sharpe??"—"}</td><td>{v.max_drawdown_pct}%</td><td>{v.trade_count}</td><td>{pct(v.win_rate)}</td><td>{pct(v.break_even_hit_rate)}</td><td>{v.net_expectancy===null?"—":signed(v.net_expectancy)}</td></tr>)}</tbody></table></div>
      <p>Text model return difference vs original: {signed(report.edge_vs_original)} percentage points · vs word count: {signed(report.edge_vs_word_count)} points. All three share the same options pricing, costs and exits.</p>
      <h3>Equity curve · USD</h3><Curves points={report.equity_curve} keys={["original","text_model","word_count"]} names={["Original","Text model","Word count"]} x="date"/>
    </section>
    <div className="proof"><section><h2>Conviction calibration <small>Prior options replay</small></h2><table><thead><tr><th>Bucket</th><th>Trades</th><th>Win rate</th><th>Break-even</th></tr></thead><tbody>{Object.entries(report.prior_research.calibration).map(([k,v])=><tr key={k}><td>{k}</td><td>{v.count}</td><td>{pct(v.win_rate)}</td><td>{pct(v.break_even_hit_rate)}</td></tr>)}</tbody></table><p>{report.prior_research.abstained} abstentions, {report.prior_research.eligible} research candidates, using past closed trades.</p></section><section><h2>Drawdown stress</h2><div className="pair">Bootstrap runs <b>{report.prior_research.stress.runs}</b></div><div className="pair">Loss fraction <b>{pct(report.prior_research.stress.loss_fraction)}</b></div><div className="pair">95th percentile drawdown <b>{pct(report.prior_research.stress.p95_drawdown)}</b></div><p>Block bootstrap over prior modeled trade P&L.</p></section></div>
    <section><h2>Out-of-sample scores <small>Last 30 scored sessions</small></h2><div className="scroll"><table><thead><tr>{["Session","Training ends","Headlines","Text score","Word score","5-day return"].map(x=><th key={x}>{x}</th>)}</tr></thead><tbody>{report.scores.slice(-30).reverse().map(r=><tr key={r.date}><td>{r.date}</td><td>{r.training_end}</td><td>{r.headline_count}</td><td className={tint(r.score)}>{signed(r.score)}</td><td>{r.lexicon.toFixed(4)}</td><td className={tint(r.forward_return)}>{pct(r.forward_return)}</td></tr>)}</tbody></table></div><p>Historical, date-only archive. Models are trained with a ten-session gap. Financial text and market data may have historical availability or selection bias. Scores have no permission to place orders.</p></section>
  </div>;
}
function Proof({ data, events }: { data: Results; events: EventRow[] }) {
  const s = data.summary;
  const [proof, set] = useState<{
    successful_executions: number;
    audit: { chain_valid: boolean; total_events: number };
  }>();
  useEffect(() => {
    const base = process.env.NEXT_PUBLIC_BULLRUN_API ?? "";
    fetch(base + "/api/proof")
      .then((r) => (r.ok ? r.json() : null))
      .then(set)
      .catch(() => {});
  }, []);
  return (
    <div className="proof">
      <section>
        <h2>
          Walk-forward results{" "}
          <small>
            {s.start} to {s.end} · {s.sessions} observations
          </small>
        </h2>
        <div className="scroll">
          <table>
            <thead>
              <tr>
                {[
                  "Portfolio",
                  "Return",
                  "Sharpe",
                  "Sortino",
                  "Max DD",
                  "Trades",
                  "Profit factor",
                ].map((x) => (
                  <th key={x}>{x}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {([s.strategy, s.spy, s.random_entry] as Stats[]).map((r, i) => (
                <tr key={i}>
                  <td>{["BullRun", "SPY buy & hold", "Random entry"][i]}</td>
                  <td className={tint(r.return_pct)}>
                    {signed(r.return_pct)}%
                  </td>
                  <td>{r.sharpe}</td>
                  <td>{r.sortino}</td>
                  <td className="red">{r.max_drawdown_pct}%</td>
                  <td>{r.trade_count ?? "—"}</td>
                  <td>{r.profit_factor ?? "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <h3>Equity · USD</h3>
        <Curves
          points={data.equity_curve}
          keys={["equity", "spy", "random"]}
          names={["Strategy", "SPY", "Random"]}
          x="date"
        />
        <h3>Underwater drawdown · %</h3>
        <div style={{ height: 142 }}>
          <ResponsiveContainer minWidth={1}>
            <AreaChart data={data.equity_curve}>
              <XAxis dataKey="date" tick={axis} minTickGap={50} />
              <YAxis tick={axis} />
              <Tooltip contentStyle={tip} />
              <Area
                dataKey="drawdown"
                stroke="#fa7182"
                fill="#76283b"
                isAnimationActive={false}
              />
            </AreaChart>
          </ResponsiveContainer>
        </div>
      </section>
      <div className="stack">
        <section>
          <h2>Exit reasons</h2>
          {Object.entries(s.strategy.exit_reason_counts).map(([k, v]) => (
            <div key={k} className="pair">
              {k}
              <b>{v}</b>
            </div>
          ))}
        </section>
        <section>
          <h2>Conviction · win rate</h2>
          {Object.entries(s.strategy.win_rate_by_conviction).map(([k, v]) => (
            <div className="pair" key={k}>
              {k}
              <b>
                {v.count} trades ·{" "}
                {v.win_rate === null ? "—" : fmt(v.win_rate * 100) + "%"}
              </b>
            </div>
          ))}
        </section>
        <section>
          <h2>Proof of execution</h2>
          <p>{events.length} modeled events · SHA-256 linked</p>
          <p>
            {proof
              ? proof.successful_executions +
                " broker fills · chain " +
                (proof.audit.chain_valid ? "valid" : "invalid")
              : "Broker proof offline"}
          </p>
          <p>
            VIX proxy, modeled spreads and fees. The strategy holds mostly cash.
            SPY is fully invested and excludes dividends.
          </p>
        </section>
      </div>
    </div>
  );
}
function Terminal({ r, data }: { r: Replay; data: Results }) {
  const [i, set] = useState(Math.max(0, r.events.length - 8)),
    [play, playing] = useState(false),
    [halt, stop] = useState(false),
    [asset, symbol] = useState<"SPY" | "BTC">("SPY"),
    [period, range] = useState(90),
    [drawer, open] = useState<EventRow | null>(null);
  const e = r.events[i],
    t = e.record,
    a = t.long_leg,
    b = t.short_leg,
    active = e.event === "entry",
    q = active ? 100 * t.quantity : 0;
  const rows = r.events
    .slice(0, i + 1)
    .reverse()
    .filter((z, j) => !j || z.event === "exit");
  const equity =
    data.equity_curve.filter((x) => x.date < e.date).at(-1)?.equity ?? 100000;
  const pnl = active
    ? (t.mid - t.fill_price) * q - 1.3 * t.quantity
    : (data.equity_curve.find((x) => x.date === e.date)?.equity ?? equity) -
      equity;
  const bars = r[asset].filter((x) => x.time < e.date).slice(-period);
  const last = bars.at(-1)!,
    change = last.close - bars.at(-2)!.close;
  const recorded: FeedDescriptor = {
    id: "recorded",
    label: "Recorded",
    state: "connected",
    lane: "ordered",
    lastMessageAt: null,
  };
  const be = a.strike + t.net_debit * (a.type === "call" ? 1 : -1);
  useEffect(() => {
    if (!play || halt) return;
    const timer = setInterval(
      () => set((n) => (n + 1) % r.events.length),
      2400,
    );
    return () => clearInterval(timer);
  }, [play, halt, r.events.length]);
  return (
    <main>
      <div className="telemetry">
        <BrokerStrip />
        <header>
          <div className="brand">
            <Activity size={26} />
            BullRun
          </div>
          <strong className="mode">REPLAY</strong>
          <FeedHealth feeds={[recorded]} className="feed">
            <FeedHealthItem feed={recorded}>
              Recorded · <FeedAge feed={recorded}>{t.quote_age}s</FeedAge>
            </FeedHealthItem>
          </FeedHealth>
          <span className="session">
            {e.date} · {active ? "Open" : "Exit"} ET
          </span>
          <button
            className="kill"
            onClick={() => {
              stop(!halt);
              playing(false);
            }}
          >
            <OctagonX size={15} />
            {halt ? "Reset replay" : "Kill switch"}
          </button>
        </header>
        <div className="metrics">
          {[
            ["Net liquidation", "$" + fmt(equity + pnl)],
            ["Daily P&L", signed(pnl)],
            ["Net delta", signed(q * (a.delta - b.delta))],
            ["Theta / day", signed(q * (a.theta - b.theta))],
            ["Vega / pt", signed(q * (a.vega - b.vega))],
            ["Net gamma", signed(q * (a.gamma - b.gamma))],
          ].map(([k, v], j) => (
            <div key={k}>
              {k}
              <b className={j === 1 ? tint(pnl) : ""}>{v}</b>
            </div>
          ))}
        </div>
      </div>
      <Tabs defaultValue="desk">
        <div className="toolbar">
          <TabsList className="nav">
            <TabsTrigger value="desk">
              <ChartCandlestick />
              Execution desk
            </TabsTrigger>
            <TabsTrigger value="proof">
              <ChartNoAxesCombined />
              Backtest & proof
            </TabsTrigger>
            <TabsTrigger value="research">News research</TabsTrigger>
          </TabsList>
          <div className="controls">
            <span>{halt ? "HALTED" : i + 1 + " / " + r.events.length}</span>
            <button
              aria-label="Restart"
              disabled={halt}
              onClick={() => {
                set(0);
                playing(false);
              }}
            >
              <RotateCcw />
            </button>
            <button
              className="play"
              disabled={halt}
              onClick={() => playing(!play)}
            >
              {play ? <Pause /> : <Play />}
              {play ? "Pause" : "Play"}
            </button>
            <button
              aria-label="Step"
              disabled={halt}
              onClick={() => {
                playing(false);
                set((i + 1) % r.events.length);
              }}
            >
              <SkipForward />
            </button>
          </div>
        </div>
        <TabsContent value="desk">
          <div className="gridDesk">
            <div className="stack">
              <section>
                <div className="instrument">
                  <div className="chips">
                    {(["SPY", "BTC"] as const).map((k) => (
                      <button
                        key={k}
                        aria-pressed={k === asset}
                        onClick={() => symbol(k)}
                      >
                        {k}
                      </button>
                    ))}
                  </div>
                  <b>{fmt(last.close)}</b>
                  <span className={tint(change)}>
                    {signed(change)} (
                    {signed((100 * change) / (last.close - change))}%)
                  </span>
                  <div className="chips right">
                    {[30, 90, 180].map((n) => (
                      <button
                        key={n}
                        aria-pressed={n === period}
                        onClick={() => range(n)}
                      >
                        {n}D
                      </button>
                    ))}
                  </div>
                </div>
                <small className="ohlc">
                  {last.time} · 1D　 O {fmt(last.open)}　 H {fmt(last.high)}　 L{" "}
                  {fmt(last.low)}　 C {fmt(last.close)}
                </small>
                <Candles bars={bars} />
              </section>
              <section>
                <h2>
                  SPY options payoff <small>Entry · BE ${fmt(be)}</small>
                </h2>
                <Curves
                  points={r.curves[e.trade]}
                  names={["T+0", "T+7", "Expiry"]}
                  keys={["today", "week", "expiry"]}
                  x="spot"
                  breakeven={be}
                />
                <div className="scroll">
                  <table>
                    <thead>
                      <tr>
                        {[
                          "Leg",
                          "Bid",
                          "Ask",
                          "Delta",
                          "Gamma",
                          "Theta",
                          "Vega",
                        ].map((x) => (
                          <th key={x}>{x}</th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {[a, b].map((l, j) => (
                        <tr key={j}>
                          <td>
                            {j ? "Sell" : "Buy"} {l.strike}
                            {l.type[0].toUpperCase()}
                          </td>
                          {[
                            l.bid,
                            l.ask,
                            l.delta,
                            l.gamma,
                            l.theta,
                            l.vega,
                          ].map((v, k) => (
                            <td key={k}>{fmt(v, k < 2 ? 2 : 3)}</td>
                          ))}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>
            </div>
            <div className="stack">
              <section>
                <h2>
                  Why this trade{" "}
                  <button
                    aria-label="Speak trade thesis"
                    onClick={() => {
                      speechSynthesis.cancel();
                      speechSynthesis.speak(
                        new SpeechSynthesisUtterance(
                          t.thesis +
                            ". Twelve checks passed. Maximum risk " +
                            fmt(t.total_risk_proposed) +
                            " dollars.",
                        ),
                      );
                    }}
                  >
                    <Volume2 size={16} />
                  </button>
                </h2>
                <div className="idea">
                  <small>SPY · {t.expiry} expiry</small>
                  <div className="pair">
                    <strong>{label(t.structure)}</strong>
                    <b className="numeric">{t.conviction_score} / 100</b>
                  </div>
                  <p>
                    {t.thesis}. {t.quantity} contracts at a{" "}
                    {fmt(Math.abs(t.net_debit))}{" "}
                    {t.net_debit > 0 ? "debit" : "credit"}. Maximum risk $
                    {fmt(t.total_risk_proposed)} before costs.
                  </p>
                  <button className="link" onClick={() => open(e)}>
                    Inspect decision <ArrowUpRight size={14} />
                  </button>
                </div>
              </section>
              <Panel kind="risk" aria-label="Risk matrix" className="matrix">
                <h2>
                  <ShieldCheck size={17} /> Risk matrix{" "}
                  <small className="numeric">
                    {t.gates.filter((g) => g.status === "PASS").length} / 12
                    passed
                  </small>
                </h2>
                <Gates trade={t} />
                <p>
                  Entry snapshot · 1 = true · USD per spread share for liquidity
                  and width. Research window includes the open.
                </p>
              </Panel>
            </div>
          </div>
          <TradeLedger rows={rows} open={open} />
        </TabsContent>
        <TabsContent value="proof">
          <Proof data={data} events={r.events} />
        </TabsContent>
        <TabsContent value="research"><NewsResearch /></TabsContent>
      </Tabs>
      <ReplayPanel recordedCases={cases.examples} />
      <details className="replay-source">
        <summary>Load replay from server</summary>
        <ReplayPanel />
      </details>
      <footer>
        <LockKeyhole size={12} /> Replay only · Historical bars, modeled quotes
        and fills. Controls affect this browser only.
      </footer>
      {drawer && <Drawer e={drawer} close={() => open(null)} />}
    </main>
  );
}
export default function Page() {
  const [data, set] = useState<[Replay, Results] | null>(null),
    [error, fail] = useState(false);
  useEffect(() => {
    Promise.all(
      ["/replay_session.json", "/backtest_results.json"].map((url) =>
        fetch(url).then((res) => res.json()),
      ),
    )
      .then(([r, d]) => {
        if (!r?.events?.length || !r.curves?.length || !d?.equity_curve?.length)
          throw Error();
        set([r, d]);
      })
      .catch(() => fail(true));
  }, []);
  return data ? (
    <Terminal r={data[0]} data={data[1]} />
  ) : (
    <main className="loading">
      <Activity />
      {error
        ? "Replay unavailable. Check the bundled session files."
        : "Loading recorded session…"}
      {error && <button onClick={() => location.reload()}>Retry</button>}
    </main>
  );
}
