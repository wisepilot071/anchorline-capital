"use client";
/** Shared primitives. Level 1 = Panel/Kpis/Rows, Level 2 = Tabs/More/BarList, Level 3 = Drawer/Table. */
import { ReactNode, useEffect, useId, useRef, useState } from "react";
import { ago, human } from "@/lib/format";
import type { Tone } from "@/lib/plain";

/* ---------- icons (1.6px strokes, decorative unless labelled) ---------- */
const PATHS: Record<string, ReactNode> = {
  ok: <><circle cx="8" cy="8" r="6.2" /><path d="M5.2 8.2l1.9 1.9 3.8-4" /></>,
  warn: <><path d="M8 2.2l6 10.6H2z" /><path d="M8 6.4v3" /><path d="M8 11.3v.01" /></>,
  bad: <><circle cx="8" cy="8" r="6.2" /><path d="M5.8 5.8l4.4 4.4M10.2 5.8l-4.4 4.4" /></>,
  info: <><circle cx="8" cy="8" r="6.2" /><path d="M8 7.2v4" /><path d="M8 4.9v.01" /></>,
  neutral: <><circle cx="8" cy="8" r="6.2" /><path d="M5.3 8h5.4" /></>,
  chevron: <path d="M6 3.5L10.5 8 6 12.5" />,
  close: <path d="M4 4l8 8M12 4l-8 8" />,
  clock: <><circle cx="8" cy="8" r="6.2" /><path d="M8 4.8V8l2.2 1.4" /></>,
  buy: <><path d="M8 13V3.5" /><path d="M4.5 7L8 3.5 11.5 7" /></>,
  sell: <><path d="M8 3v9.5" /><path d="M4.5 9L8 12.5 11.5 9" /></>,
  mail: <><rect x="2" y="3.5" width="12" height="9" rx="1.5" /><path d="M2.5 4.5L8 8.6l5.5-4.1" /></>,
  spark: <><path d="M8 2.2v3M8 10.8v3M2.2 8h3M10.8 8h3" /><circle cx="8" cy="8" r="1.6" /></>,
  external: <><path d="M9.5 2.5h4v4" /><path d="M13.5 2.5L7.5 8.5" /><path d="M12 9.5v3.5H3V4h3.5" /></>,
  grid: <><rect x="2.5" y="2.5" width="4.5" height="4.5" rx="1" /><rect x="9" y="2.5" width="4.5" height="4.5" rx="1" /><rect x="2.5" y="9" width="4.5" height="4.5" rx="1" /><rect x="9" y="9" width="4.5" height="4.5" rx="1" /></>,
  monitor: <><rect x="2" y="2.8" width="12" height="8.4" rx="1.4" /><path d="M5.5 13.6h5M8 11.2v2.4" /></>,
  bars: <><path d="M3.5 13.5V8.5M8 13.5V3M12.5 13.5V6.5" /></>,
  wallet: <><rect x="2" y="3.5" width="12" height="9.5" rx="1.6" /><path d="M2 6.2h9.6a2.4 2.4 0 0 1 2.4 2.4" /><path d="M11 9.4h.01" /></>,
  history: <><path d="M2.6 8a5.4 5.4 0 1 0 1.6-3.8" /><path d="M2.4 2.6v2.6H5" /><path d="M8 5.2V8l2 1.3" /></>,
  home: <><path d="M2.5 7.2L8 2.8l5.5 4.4" /><path d="M4 6.2v7.3h8V6.2" /></>,
  search: <><circle cx="7" cy="7" r="4.6" /><path d="M10.4 10.4l3.2 3.2" /></>,
  logo: <path d="M5.2 5.4c-1.5 0-2.7 1.2-2.7 2.6s1.2 2.6 2.7 2.6c2.4 0 3.2-5.2 5.6-5.2 1.5 0 2.7 1.2 2.7 2.6s-1.2 2.6-2.7 2.6c-2.4 0-3.2-5.2-5.6-5.2z" />,
};
/** Categorical slots for dark surfaces, fixed order (dataviz validator: all checks pass on #18181b and on the navy panel #111723).
 * Cash and "other" use the neutral grey, never a categorical hue. Gain/loss colours are reserved. */
export const SERIES = ["#338ced", "#e24d8b", "#d28e05", "#9887ef", "#00a888", "#e76624"];
export const NEUTRAL = "#52525b";

/** Change pill: signed value ("+1.88%" / "−0.62%"). The sign carries direction; colour only reinforces it. */
export function Delta({ v, digits = 2, ratio = true, suffix = "%" }: { v: any; digits?: number; ratio?: boolean; suffix?: string }) {
  const x = v === null || v === undefined || v === "" ? null : Number(v) * (ratio ? 100 : 1);
  if (x === null || Number.isNaN(x)) return <span className="delta flat">—</span>;
  const dir = x > 0 ? "up" : x < 0 ? "down" : "flat";
  return <span className={`delta ${dir}`}>{dir === "up" ? "+" : dir === "down" ? "−" : ""}{Math.abs(x).toFixed(digits)}{suffix}</span>;
}

/** "Where the money is": donut + legend with share and amount. Values must be real amounts.
 * 2px surface gaps between segments; identity is never colour alone (every slice is named in the legend). */
export function AllocationBreakdown({ items, format, centre, centreLabel }: { items: { label: string; value: number; cash?: boolean }[]; format: (v: number) => string; centre?: string; centreLabel?: string }) {
  const total = items.reduce((a, b) => a + Math.max(0, b.value), 0);
  if (!total) return <div className="empty">No value to show yet.</div>;
  let k = 0;
  const rows = items.filter((i) => i.value > 0).map((i) => ({ ...i, color: i.cash ? NEUTRAL : SERIES[k++ % SERIES.length], share: (i.value / total) * 100 }));
  const R = 56, W = 16, C = 2 * Math.PI * R, gap = rows.length > 1 ? 2.5 : 0;
  let off = 0;
  return (
    <div className="alloc">
      <div className="donut" role="img" aria-label={rows.map((r) => `${r.label} ${r.share.toFixed(1)}%`).join(", ")}>
        <svg width={136} height={136} viewBox="0 0 136 136">
          <circle cx={68} cy={68} r={R} fill="none" stroke="var(--panel-3)" strokeWidth={W} />
          {rows.map((r) => {
            const len = (r.share / 100) * C;
            const el = <circle key={r.label} cx={68} cy={68} r={R} fill="none" stroke={r.color} strokeWidth={W}
              strokeDasharray={`${Math.max(0, len - gap)} ${C}`} strokeDashoffset={-off}><title>{`${r.label}: ${r.share.toFixed(1)}%`}</title></circle>;
            off += len;
            return el;
          })}
        </svg>
        <div className="center"><b>{centre ?? rows.length}</b><span>{centreLabel ?? "parts"}</span></div>
      </div>
      <ul className="alloc-legend">
        {rows.map((r) => (
          <li key={r.label}><span className="sw" style={{ background: r.color }} aria-hidden /><span>{r.label}<span className="amt">{format(r.value)}</span></span><span className="val">{r.share.toFixed(1)}%</span></li>
        ))}
      </ul>
    </div>
  );
}
export function Icon({ name, size = 16, label }: { name: keyof typeof PATHS | string; size?: number; label?: string }) {
  return (
    <svg width={size} height={size} viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.6} strokeLinecap="round" strokeLinejoin="round"
      role={label ? "img" : undefined} aria-label={label} aria-hidden={label ? undefined : true}>{PATHS[name] || PATHS.neutral}</svg>
  );
}

/** Status is always icon + words; colour only reinforces it. */
export function Status({ tone, children }: { tone: Tone; children: ReactNode }) {
  return <span className={`status ${tone}`}><Icon name={tone} size={15} />{children}</span>;
}
export function StateTag({ value }: { value: string | null | undefined }) {
  if (!value) return <span className="muted">—</span>;
  const tone: Tone = /REJECT|FAIL|BLOCK|ERROR|UNAUTHORIZED|SUSPICIOUS|DEAD|MISMATCH|CRITICAL|HIGH|INVALID|BROKEN|BREACH/.test(value) ? "bad"
    : /VERIFIED|APPLIED|SENT|FILLED|HEALTHY|PASS|SUCCEEDED|CLOSED|APPROVED|VALID|CONSUMED|ACTIVE|ENABLED|OK$/.test(value) ? "ok"
    : /AWAITING|STALE|WARN|MEDIUM|PENDING|DEGRADED|RETRY|MONITOR/.test(value) ? "warn" : "neutral";
  return <Status tone={tone}>{human(value)}</Status>;
}

export function Panel({ title, hint, action, children, className = "" }: { title?: ReactNode; hint?: ReactNode; action?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={`panel ${className}`}>
      {(title || hint || action) && <div className="panel-head"><h2>{title}</h2>{action || (hint && <span className="hint">{hint}</span>)}</div>}
      {children}
    </section>
  );
}

/** A value that briefly highlights when it changes (respects reduced motion via CSS). */
function Flash({ value, children }: { value: string; children: ReactNode }) {
  const prev = useRef(value);
  const [k, setK] = useState(0);
  useEffect(() => { if (prev.current !== value) { prev.current = value; setK((x) => x + 1); } }, [value]);
  return <span key={k} className={k ? "flash" : ""}>{children}</span>;
}
export interface KpiItem { label: string; value: ReactNode; raw?: string; sub?: ReactNode }
export function Kpis({ items }: { items: KpiItem[] }) {
  return (
    <div className={`kpis ${items.length === 3 ? "three" : ""}`}>
      {items.slice(0, 4).map((k) => (
        <div className="kpi" key={k.label}>
          <div className="kpi-label">{k.label}</div>
          <div className="kpi-value"><Flash value={k.raw ?? String(k.value)}>{k.value}</Flash></div>
          {k.sub && <div className="kpi-sub">{k.sub}</div>}
        </div>
      ))}
    </div>
  );
}

/** Secondary tabs, kept in the URL (?tab=) so a view can be linked and survives refresh. */
export function useTab<T extends string>(tabs: readonly T[], fallback: T): [T, (t: T) => void] {
  const [tab, setTabState] = useState<T>(fallback);
  useEffect(() => {
    const q = new URLSearchParams(location.search).get("tab") as T | null;
    if (q && tabs.includes(q)) setTabState(q);
  }, [tabs]);
  const setTab = (t: T) => {
    setTabState(t);
    const u = new URL(location.href); u.searchParams.set("tab", t); history.replaceState(null, "", u.toString());
  };
  return [tab, setTab];
}
export function Tabs<T extends string>({ tabs, value, onChange, label }: { tabs: { id: T; label: string }[]; value: T; onChange: (t: T) => void; label: string }) {
  const id = useId();
  const refs = useRef<(HTMLButtonElement | null)[]>([]);
  function onKey(e: React.KeyboardEvent, i: number) {
    if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
    const n = (i + (e.key === "ArrowRight" ? 1 : -1) + tabs.length) % tabs.length;
    onChange(tabs[n].id); refs.current[n]?.focus();
  }
  return (
    <div className="subtabs" role="tablist" aria-label={label}>
      {tabs.map((t, i) => (
        <button key={t.id} ref={(el) => { refs.current[i] = el; }} role="tab" id={`${id}-${t.id}`} aria-selected={value === t.id}
          tabIndex={value === t.id ? 0 : -1} onClick={() => onChange(t.id)} onKeyDown={(e) => onKey(e, i)}>{t.label}</button>
      ))}
    </div>
  );
}
export function TabPanel({ children, label }: { children: ReactNode; label: string }) {
  return <div className="tabpanel" role="tabpanel" aria-label={label} key={label}>{children}</div>;
}

/** Level 2/3 disclosure: closed by default. */
export function More({ summary, children, open = false }: { summary: ReactNode; children: ReactNode; open?: boolean }) {
  return (
    <details className="more" open={open || undefined}>
      <summary><Icon name="chevron" size={14} />{summary}</summary>
      <div className="more-body">{children}</div>
    </details>
  );
}

/** Level 3: side drawer with Esc to close, focus moved in and restored on close. */
export function Drawer({ open, onClose, title, sub, children, footer }: { open: boolean; onClose: () => void; title: ReactNode; sub?: ReactNode; children: ReactNode; footer?: ReactNode }) {
  const panel = useRef<HTMLDivElement>(null);
  const opener = useRef<Element | null>(null);
  // Keep the latest onClose without re-running the effect: pages re-render on every poll, and re-running
  // would steal keyboard focus back to the panel each time.
  const closeRef = useRef(onClose);
  closeRef.current = onClose;
  useEffect(() => {
    if (!open) return;
    opener.current = document.activeElement;
    panel.current?.focus();
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") closeRef.current(); };
    document.addEventListener("keydown", onKey);
    const prev = document.body.style.overflow; document.body.style.overflow = "hidden";
    return () => { document.removeEventListener("keydown", onKey); document.body.style.overflow = prev; (opener.current as HTMLElement | null)?.focus?.(); };
  }, [open]);
  if (!open) return null;
  return (
    <>
      <div className="scrim" onClick={onClose} aria-hidden />
      <div className="drawer" role="dialog" aria-modal="true" aria-label={typeof title === "string" ? title : "Details"} tabIndex={-1} ref={panel}>
        <div className="drawer-head">
          <div><h2>{title}</h2>{sub && <div className="sub">{sub}</div>}</div>
          <div style={{ display: "flex", gap: 10, alignItems: "center" }}>{footer}<button className="drawer-close" onClick={onClose} aria-label="Close details"><Icon name="close" /></button></div>
        </div>
        <div className="drawer-body">{children}</div>
      </div>
    </>
  );
}

/** Single-hue magnitude list, optional limit marker (e.g. exposure vs 10%). */
export function BarList({ rows, max, limit, format, empty = "Nothing to show." }: {
  rows: { label: ReactNode; value: number; tone?: "neutral" | "over" }[]; max?: number; limit?: number; format: (v: number) => string; empty?: string;
}) {
  if (!rows.length) return <div className="empty">{empty}</div>;
  const top = Math.max(max ?? 0, limit ?? 0, ...rows.map((r) => r.value)) || 1;
  return (
    <div className="barlist">
      {rows.map((r, i) => (
        <div className="bar-row" key={i}>
          <span>{r.label}</span>
          <span className="bar-track" aria-hidden>
            <span className={`bar-fill ${r.tone || ""}`} style={{ width: `${Math.max(0, (r.value / top) * 100)}%` }} />
            {limit !== undefined && <span className="bar-limit" style={{ left: `${(limit / top) * 100}%` }} />}
          </span>
          <span className="figure num">{format(r.value)}</span>
        </div>
      ))}
    </div>
  );
}

export function EnvStatus({ env, lastOk, stale, error }: { env?: string; lastOk: number | null; stale: boolean; error: string | null }) {
  const paper = env === "PAPER";
  const fresh = error && !lastOk ? "Backend unreachable" : error || stale ? `Stale · ${ago(lastOk)}` : `Snapshot · ${ago(lastOk)}`;
  const tone: Tone = error || stale ? "bad" : "ok";
  return (
    <span className="status-pill" aria-live="polite">
      <span className={`env ${paper ? "paper" : ""}`}>{paper ? "Alpaca paper trading" : "Simulation — not broker data"}</span>
      <span className="sep" />
      <Status tone={tone}>{fresh}</Status>
    </span>
  );
}

export function Table<T>({ rows, cols, empty = "Nothing to show yet.", rowKey }: {
  rows: T[] | undefined | null; empty?: string; rowKey?: (r: T, i: number) => string;
  cols: { h: string; r: (row: T) => ReactNode; num?: boolean }[];
}) {
  if (!rows || rows.length === 0) return <div className="empty">{empty}</div>;
  return (
    <div className="table-wrap">
      <table>
        <thead><tr>{cols.map((c) => <th key={c.h} className={c.num ? "num" : ""}>{c.h}</th>)}</tr></thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={rowKey ? rowKey(r, i) : i}>{cols.map((c) => <td key={c.h} className={c.num ? "num" : ""}>{c.r(r)}</td>)}</tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function Loading() { return <div className="stack"><div className="skeleton" /><div className="skeleton" style={{ height: 260 }} /></div>; }

export function ErrorNote({ error }: { error: string | null }) {
  return error ? <div className="alert bad" role="alert"><Icon name="bad" /><div className="alert-body">Could not load the latest data ({error}). Showing the last values received.</div></div> : null;
}
