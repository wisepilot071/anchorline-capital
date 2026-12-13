"use client";
/** Charts (spec 32). Colours come from the design tokens; every chart has a text alternative. */
import {
  Area, AreaChart, Bar, BarChart, CartesianGrid, Cell, Line, LineChart, ReferenceLine,
  ResponsiveContainer, Tooltip, XAxis, YAxis, Legend,
} from "recharts";
import { useEffect, useState } from "react";

import { SERIES } from "./ui";
/** Dark-surface tokens. Single-series charts use the accent blue; gain/loss stay reserved for P&L. */
const C = { ink: "#e8edf5", teal: "#338ced", brass: "#d28e05", slate: "#8b96a8", gain: "#2fd17a", loss: "#f05d5e", line: "#1e2738", base: "#8b96a8" };
const tick = { fill: C.slate, fontSize: 11, fontFamily: "var(--sans)" };
const money = (v: number) => `$${v.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const etLabel = (l: any) => new Date(l).toLocaleString("en-GB", { timeZone: "America/New_York", weekday: "short", day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" }) + " ET";
/** Tick precision adapts to the data range so small moves never collapse into identical labels. */
function usdTick(values: number[]) {
  const span = Math.max(...values) - Math.min(...values);
  return (v: number) => (span >= 20000 ? `$${(v / 1000).toFixed(0)}k` : span >= 2000 ? `$${(v / 1000).toFixed(1)}k` : span >= 20 ? `$${Math.round(v).toLocaleString("en-US")}` : `$${v.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`);
}
function pctTick(values: number[]) {
  const span = Math.max(...values, 0) - Math.min(...values, 0);
  const d = span >= 5 ? 1 : span >= 0.5 ? 2 : 3;
  return (v: number) => `${v.toFixed(d)}%`;
}
const shortDate = (iso: string) => new Date(iso).toLocaleDateString("en-GB", { day: "2-digit", month: "short", timeZone: "America/New_York" });

function useReducedMotion() {
  const [r, setR] = useState(false);
  useEffect(() => { const m = window.matchMedia("(prefers-reduced-motion: reduce)"); setR(m.matches); }, []);
  return r;
}

function Empty({ label }: { label: string }) { return <div className="empty">{label}</div>; }

const RANGES = [["1D", 1], ["3D", 3], ["All", 0]] as const;
export function EquityChart({ points, initial = 100000, height = 280, label = "Portfolio value", ranges = true }: { points: { t: string; equity: string }[]; initial?: number; height?: number; label?: string; ranges?: boolean }) {
  const [range, setRange] = useState<number>(0);
  if (!points?.length) return <Empty label="No portfolio snapshots yet." />;
  const all = points.map((p) => ({ t: p.t, v: Number(p.equity) }));
  const end = new Date(all[all.length - 1].t).getTime();
  const cut = range ? all.filter((d) => new Date(d.t).getTime() >= end - range * 86400000) : all;
  const data = (cut.length > 1 ? cut : all).map((d, i, arr) => ({ ...d, chg: i ? d.v - arr[i - 1].v : 0 }));
  const first = data[0].v, last = data[data.length - 1].v;
  return (
    <div>
      {ranges && (
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 8, gap: 12, flexWrap: "wrap" }}>
          <span className="note">Over this period: <span className={last - first > 0 ? "gain" : last - first < 0 ? "loss" : ""}>{last - first >= 0 ? "+" : "−"}{money(Math.abs(last - first))}</span></span>
          <div className="ranges" role="group" aria-label="Time range">
            {RANGES.map(([l, d]) => <button key={l} type="button" aria-pressed={range === d} onClick={() => setRange(d)}>{l}</button>)}
          </div>
        </div>
      )}
      <div role="img" aria-label={`${label} over time, latest ${last.toFixed(2)} US dollars`} style={{ height }}>
        <ResponsiveContainer>
          <AreaChart data={data} margin={{ top: 8, right: 8, left: 0, bottom: 0 }}>
            <defs><linearGradient id="eqfill" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stopColor={C.teal} stopOpacity={0.28} /><stop offset="100%" stopColor={C.teal} stopOpacity={0} /></linearGradient></defs>
            <CartesianGrid stroke={C.line} vertical={false} />
            <XAxis dataKey="t" tickFormatter={shortDate} tick={tick} minTickGap={50} axisLine={false} tickLine={false} />
            <YAxis tick={tick} width={78} axisLine={false} tickLine={false} domain={["auto", "auto"]} tickFormatter={usdTick(data.map((d) => d.v).concat(initial))} />
            <Tooltip cursor={{ stroke: C.teal, strokeDasharray: "3 3" }} content={({ active, payload, label: l }: any) => active && payload?.length ? (
              <div className="chart-tip">
                <div className="t">{etLabel(l)}</div>
                <div>{label}: {money(payload[0].payload.v)}</div>
                <div>Change: <span className={payload[0].payload.chg > 0 ? "gain" : payload[0].payload.chg < 0 ? "loss" : ""}>{payload[0].payload.chg >= 0 ? "+" : "−"}{money(Math.abs(payload[0].payload.chg))}</span></div>
              </div>) : null} />
            <ReferenceLine y={initial} stroke={C.base} strokeDasharray="4 4" label={{ value: "starting value", fill: C.slate, fontSize: 11, position: "insideTopLeft" }} />
            <Area type="linear" dataKey="v" baseValue="dataMin" stroke={C.teal} strokeWidth={2} fill="url(#eqfill)" dot={false} activeDot={{ r: 5, stroke: "#111723", strokeWidth: 2, fill: C.teal }} isAnimationActive={false} />
          </AreaChart>
        </ResponsiveContainer>
      </div>
    </div>
  );
}

export function DrawdownChart({ series }: { series: { t: string; drawdown: string }[] }) {
  const rm = useReducedMotion();
  if (!series?.length) return <Empty label="No drawdown history yet." />;
  const data = series.map((p) => ({ t: p.t, v: Number(p.drawdown) * 100 }));
  return (
    <div role="img" aria-label="Drawdown from peak, percent" style={{ height: 180 }}>
      <ResponsiveContainer>
        <AreaChart data={data} margin={{ top: 8, right: 8, left: 8, bottom: 0 }}>
          <CartesianGrid stroke={C.line} vertical={false} />
          <XAxis dataKey="t" tickFormatter={shortDate} tick={tick} minTickGap={40} axisLine={false} tickLine={false} />
          <YAxis tick={tick} width={58} axisLine={false} tickLine={false} tickFormatter={pctTick(data.map((d) => d.v))} />
          <Tooltip cursor={{ fill: "rgba(110,168,254,0.06)" }} formatter={(v: any) => [`${Number(v).toFixed(3)}%`, "Drawdown"]} />
          <Area type="monotone" dataKey="v" stroke={C.loss} fill={C.loss} fillOpacity={0.15} isAnimationActive={!rm} animationDuration={300} />
        </AreaChart>
      </ResponsiveContainer>
    </div>
  );
}

export function RealizedPnLChart({ series }: { series: { t: string; ticker: string; pnl: string; cumulative: string }[] }) {
  const rm = useReducedMotion();
  if (!series?.length) return <Empty label="No completed trades yet." />;
  const data = series.map((p, i) => ({ k: `${i + 1}. ${p.ticker}`, pnl: Number(p.pnl), cum: Number(p.cumulative) }));
  return (
    <div role="img" aria-label="Realized profit and loss per completed trade" style={{ height: 220 }}>
      <ResponsiveContainer>
        <BarChart data={data} margin={{ top: 8, right: 8, left: 8, bottom: 0 }}>
          <CartesianGrid stroke={C.line} vertical={false} />
          <XAxis dataKey="k" tick={tick} axisLine={false} tickLine={false} />
          <YAxis tick={tick} width={60} axisLine={false} tickLine={false} tickFormatter={(v) => `$${Number(v).toFixed(Math.abs(v) < 10 ? 2 : 0)}`} />
          <Tooltip cursor={{ fill: "rgba(110,168,254,0.06)" }} formatter={(v: any, n: any) => [`$${Number(v).toFixed(2)}`, n === "pnl" ? "Trade P&L" : "Cumulative"]} />
          <ReferenceLine y={0} stroke={C.slate} />
          <Bar dataKey="pnl" radius={[4, 4, 0, 0]} isAnimationActive={!rm} animationDuration={250}>{data.map((d, i) => <Cell key={i} fill={d.pnl >= 0 ? C.gain : C.loss} />)}</Bar>
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}

export function SourceReliabilityChart({ updates, names }: { updates: any[]; names: Record<string, string> }) {
  const rm = useReducedMotion();
  if (!updates?.length) return <Empty label="No source learning updates yet (only confirmed completed trades update sources)." />;
  const factual = updates.filter((u) => u.dimension === "factual_reliability");
  const ids = Array.from(new Set(factual.map((u) => u.source_id)));
  const rows: any[] = [];
  factual.forEach((u, i) => { const r: any = { i: i + 1 }; r[u.source_id] = Number(u.updated_weight); rows.push(r); });
  return (
    <div role="img" aria-label="Factual reliability of each source over successive evaluations" style={{ height: 240 }}>
      <ResponsiveContainer>
        <LineChart data={rows} margin={{ top: 8, right: 8, left: 8, bottom: 0 }}>
          <CartesianGrid stroke={C.line} vertical={false} />
          <XAxis dataKey="i" tick={tick} label={{ value: "evaluation #", fill: C.slate, fontSize: 11, position: "insideBottomRight", offset: -2 }} />
          <YAxis tick={tick} width={40} domain={[0, 100]} />
          <Tooltip />
          <Legend iconSize={9} wrapperStyle={{ fontSize: 12 }} />
          {ids.map((id, k) => <Line key={id} dataKey={id} name={names[id] || id} stroke={SERIES[k % SERIES.length]} connectNulls dot={{ r: 2 }} isAnimationActive={false} />)}
        </LineChart>
      </ResponsiveContainer>
    </div>
  );
}

export function EventPerformanceChart({ rows }: { rows: any[] }) {
  const rm = useReducedMotion();
  if (!rows?.length) return <Empty label="No event-type statistics yet." />;
  const data = rows.map((r) => ({ t: r.event_type, v: Number(r.average_return) * 100, n: r.sample_count }));
  return (
    <div role="img" aria-label="Shrunk average return by event type" style={{ height: 220 }}>
      <ResponsiveContainer>
        <BarChart data={data} margin={{ top: 8, right: 8, left: 8, bottom: 0 }}>
          <CartesianGrid stroke={C.line} vertical={false} />
          <XAxis dataKey="t" tick={tick} axisLine={false} tickLine={false} />
          <YAxis tick={tick} width={58} axisLine={false} tickLine={false} tickFormatter={pctTick(data.map((d) => d.v))} />
          <Tooltip cursor={{ fill: "rgba(110,168,254,0.06)" }} formatter={(v: any, _n: any, p: any) => [`${Number(v).toFixed(3)}% (n=${p.payload.n})`, "Avg return (shrunk)"]} />
          <ReferenceLine y={0} stroke={C.slate} />
          <Bar dataKey="v" radius={[4, 4, 0, 0]} isAnimationActive={!rm}>{data.map((d, i) => <Cell key={i} fill={d.v >= 0 ? C.gain : C.loss} />)}</Bar>
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}

export function CostChart({ daily }: { daily: any[] }) {
  const rm = useReducedMotion();
  if (!daily?.length) return <Empty label="No cost data." />;
  const data = daily.map((d) => ({ t: d.date.slice(5), known: Number(d.known_cost_usd), unknown: d.unknown_cost_items }));
  return (
    <div role="img" aria-label="Known daily cost; days with unknown cost items are flagged" style={{ height: 220 }}>
      <ResponsiveContainer>
        <BarChart data={data} margin={{ top: 8, right: 8, left: 8, bottom: 0 }}>
          <CartesianGrid stroke={C.line} vertical={false} />
          <XAxis dataKey="t" tick={tick} axisLine={false} tickLine={false} />
          <YAxis tick={tick} width={50} axisLine={false} tickLine={false} tickFormatter={(v) => `$${v}`} />
          <Tooltip cursor={{ fill: "rgba(110,168,254,0.06)" }} formatter={(v: any, n: any, p: any) => [n === "known" ? `$${Number(v).toFixed(4)}${p.payload.unknown ? ` (+${p.payload.unknown} unknown items)` : ""}` : v, n === "known" ? "Known cost" : n]} />
          <Bar dataKey="known" radius={[4, 4, 0, 0]} isAnimationActive={!rm}>{data.map((d, i) => <Cell key={i} fill={d.unknown ? C.brass : C.teal} />)}</Bar>
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}
