"use client";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { ReactNode, useEffect, useId, useMemo, useState } from "react";
import { Role, Session, View, ensureSession, homeFor, listFamilies, openView } from "@/lib/api";
import { usePoll } from "@/lib/usePoll";
import { usd } from "@/lib/format";
import { oppByPosition } from "@/lib/derive";
import { EnvStatus, Icon } from "./ui";

type Area = "head" | "executive" | "family";
/** One navigation per stakeholder. Karthik: five destinations; Mr Anand and families: two each. */
const NAV: Record<Area, [string, string, string][]> = {
  head: [["/head", "Overview", "grid"], ["/head/intelligence", "Intelligence", "monitor"], ["/head/portfolio", "Portfolio", "bars"], ["/head/risk", "Risk & Controls", "wallet"], ["/head/email", "Email", "mail"], ["/head/system", "System", "history"]],
  executive: [["/executive", "Overview", "grid"], ["/executive/performance", "Performance", "bars"]],
  family: [["/family", "My Portfolio", "grid"], ["/family/activity", "Investment Activity", "history"]],
};
function area(path: string): Area {
  return path.startsWith("/family") ? "family" : path.startsWith("/executive") ? "executive" : "head";
}
/** Data each view already loads; the ticker strip only re-presents it (no extra market data, nothing invented). */
const STRIP: Record<Area, string> = { head: "/api/head/portfolio", executive: "/api/executive/summary", family: "/api/family/me" };

export default function Shell({ title, sub, allow, children }: { title: string; sub?: ReactNode; allow: Role[]; children: ReactNode }) {
  const path = usePathname();
  const [sess, setSess] = useState<Session | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [families, setFamilies] = useState<{ family_id: string; name: string }[]>([]);
  useEffect(() => {
    // No login page: keep the current view if it may see this page, otherwise open the view this page belongs to.
    ensureSession().then((s) => allow.includes(s.role) ? setSess(s) : setFailed("this page is not available for the selected view"))
      .catch((e) => setFailed(String(e?.message || e)));
  }, [allow, path]);
  useEffect(() => { listFamilies().then(setFamilies).catch(() => setFamilies([])); }, []);
  const ar = area(path);
  const sync = usePoll<any>(sess ? "/api/sync" : null, 10000);
  const strip = usePoll<any>(sess ? STRIP[ar] : null, 30000);
  async function switchTo(value: string) {
    const [view, fid] = value.split(":") as [View, string | undefined];
    const s = await openView(view, fid || null);
    location.assign(homeFor(s.role)); // full reload so every panel refetches with the new view
  }
  const nav = NAV[ar];
  const navPath = path.startsWith("/head/decision") ? "/head/intelligence" : path;
  const current = !sess ? "" : sess.role === "INVESTMENT_HEAD" ? "head" : sess.role === "EXECUTIVE_VIEWER" ? "executive" : `family:${sess.family_id}`;
  const famName = families.find((f) => f.family_id === sess?.family_id)?.name;
  const initials = !sess ? "…" : sess.role === "INVESTMENT_HEAD" ? "K" : sess.role === "EXECUTIVE_VIEWER" ? "A" : (famName?.match(/\d+/)?.[0] ? `F${famName.match(/\d+/)![0]}` : "F");
  const who = !sess ? "" : sess.role === "INVESTMENT_HEAD" ? "Karthik, investment head" : sess.role === "EXECUTIVE_VIEWER" ? "Mr Anand, owner" : famName || "Family";
  const chips = useMemo(() => tickerChips(ar, strip.data), [ar, strip.data]);

  const env = String(sync.data?.environment || "").toUpperCase();
  const paper = env.includes("PAPER");
  return (
    <div className="app">
      <header className="topbar">
        <div className="topbar-inner">
          <Link href={nav[0][0]} className="brand" aria-label="Anchorline Capital home">
            <span className="brand-mark" aria-hidden><Icon name="logo" size={18} /></span>Anchorline
          </Link>
          <nav className="primary-nav" aria-label="Primary">
            {nav.map(([href, label]) => {
              const on = navPath === href || (href !== nav[0][0] && navPath.startsWith(href + "/"));
              return <Link key={href} href={href} aria-current={on ? "page" : undefined}>{label}</Link>;
            })}
          </nav>
          <div className="top-right">
            {ar === "head" && sess && <TickerSearch />}
            <div className="viewer">
              <span className="avatar" title={who} aria-hidden>{initials}</span>
              <div className="viewer-text">
                <span className="nm">{who.split(",")[0] || "…"}</span>
                <label className="view-switch">
                  <span className="sr-only">Viewing as</span>
                  <select value={current} onChange={(e) => switchTo(e.target.value)} aria-label="Viewing as">
                    {!current && <option value="">…</option>}
                    <option value="head">Investment head (Karthik)</option>
                    <option value="executive">Owner (Mr Anand)</option>
                    {families.map((f) => <option key={f.family_id} value={`family:${f.family_id}`}>{f.name}</option>)}
                  </select>
                </label>
              </div>
            </div>
          </div>
        </div>
        <div className="tickers" aria-label="Environment, open positions and latest completed trades">
          <span className={`strip-status${paper ? " paper" : ""}`}><span className="dot" aria-hidden />
            {!sync.data ? "Checking environment…" : paper ? "Alpaca paper account · no real money" : "Simulation · not broker data"}</span>
          {sync.data?.published_at && <span className="strip-status">{Date.now() - Date.parse(sync.data.published_at) > 300000 ? "Delayed · " : ""}Updated {new Date(sync.data.published_at).toLocaleTimeString()}</span>}
          {chips.map((c) => {
            const dir = c.change === null ? "flat" : c.change > 0 ? "up" : c.change < 0 ? "down" : "flat";
            const inner = <><span className="sym">{c.ticker}</span>{c.price && <span className="px">{c.price}</span>}
              <span className={`chg ${dir}`}>{c.change === null ? "—" : `${c.change > 0 ? "+" : c.change < 0 ? "−" : ""}${Math.abs(c.change * 100).toFixed(2)}%`}</span>
              <span className="sr-only">{c.open ? "open position, unrealised" : "last completed trade"}</span></>;
            const t = c.open ? "Open position (unrealised)" : "Last completed trade";
            return c.href ? <Link key={c.key} href={c.href} className="tick" title={t}>{inner}</Link>
              : <span key={c.key} className="tick" title={t}>{inner}</span>;
          })}
        </div>
      </header>

      <main className="page" id="main" key={path}>
        {failed ? <div className="alert bad" role="alert">The dashboard could not open: {failed}</div> : !sess ? null : (
          <>
            <div className="page-head">
              <div><h1>{title}</h1>{sub && <p className="sub">{sub}</p>}</div>
              <EnvStatus env={sync.data?.environment} lastOk={sync.data?.snapshot_at ? Date.parse(sync.data.snapshot_at) : sync.lastOk} stale={(!!sync.data?.snapshot_at && Date.now() - Date.parse(sync.data.snapshot_at) > 300000) || sync.stale || !!sync.data?.stale || (!!sync.data?.published_at && Date.now() - Date.parse(sync.data.published_at) > 300000)} error={sync.error} />
            </div>
            {children}
          </>
        )}
      </main>
    </div>
  );
}

interface Chip { key: string; ticker: string; price?: string; change: number | null; open: boolean; href?: string }
/** Open positions (unrealised move) first, then the latest completed trade per ticker (realised return). */
function tickerChips(ar: Area, d: any): Chip[] {
  if (!d) return [];
  const out: Chip[] = [];
  const seen = new Set<string>();
  const holdings = ar === "family" ? [] : d.holdings || [];
  holdings.forEach((h: any) => {
    const cost = Number(h.average_entry_price) * Number(h.quantity);
    out.push({ key: `h-${h.position_id || h.ticker}`, ticker: h.ticker, price: h.latest_price ? usd(h.latest_price) : undefined,
      change: cost && h.unrealized_pnl !== null ? Number(h.unrealized_pnl) / cost : null, open: true,
      href: ar === "head" && h.opportunity_id ? `/head/decision/${h.opportunity_id}` : undefined });
    seen.add(h.ticker);
  });
  const trades = ar === "head" ? d.trades || [] : d.recent_trades || [];
  const map = ar === "head" ? oppByPosition(d.orders) : {};
  [...trades].sort((a: any, b: any) => (a.exit_at < b.exit_at ? 1 : -1)).forEach((t: any) => {
    if (seen.has(t.ticker)) return;
    seen.add(t.ticker);
    out.push({ key: `t-${t.trade_id || t.ticker}`, ticker: t.ticker, price: t.avg_exit_price ? usd(t.avg_exit_price) : undefined,
      change: t.realized_return ?? t.return ?? null, open: false,
      href: ar === "head" && map[t.position_id] ? `/head/decision/${map[t.position_id]}` : undefined });
  });
  return out.slice(0, 12);
}

/** Karthik only: jump to any stock's decision trail by ticker or headline. */
function TickerSearch() {
  const router = useRouter();
  const [q, setQ] = useState("");
  const [open, setOpen] = useState(false);
  const [sel, setSel] = useState(0);
  const listId = useId();
  const pipe = usePoll<any>(open || q ? "/api/head/pipeline" : null, 60000);
  const intel = usePoll<any>(open || q ? "/api/head/intelligence" : null, 120000);
  const titles: Record<string, string> = {};
  (intel.data?.events || []).forEach((e: any) => { titles[e.event_id] = e.title; });
  const term = q.trim().toLowerCase();
  const hits = !term ? [] : (pipe.data?.opportunities || [])
    .filter((o: any) => o.ticker.toLowerCase().includes(term) || (titles[o.event_id] || "").toLowerCase().includes(term))
    .slice(0, 8);
  function go(i: number) { const h = hits[i]; if (h) { setOpen(false); setQ(""); router.push(`/head/decision/${h.opportunity_id}`); } }
  return (
    <div className="search">
      <Icon name="search" size={15} />
      <input type="search" value={q} placeholder="Search stocks or news" aria-label="Search stocks or news"
        role="combobox" aria-expanded={open && !!term} aria-controls={listId} aria-autocomplete="list"
        aria-activedescendant={hits[sel] ? `${listId}-${sel}` : undefined}
        onChange={(e) => { setQ(e.target.value); setSel(0); setOpen(true); }} onFocus={() => setOpen(true)}
        onBlur={() => setTimeout(() => setOpen(false), 150)}
        onKeyDown={(e) => {
          if (e.key === "ArrowDown") { e.preventDefault(); setSel((s) => Math.min(s + 1, hits.length - 1)); }
          else if (e.key === "ArrowUp") { e.preventDefault(); setSel((s) => Math.max(s - 1, 0)); }
          else if (e.key === "Enter") { e.preventDefault(); go(sel); }
          else if (e.key === "Escape") { setOpen(false); }
        }} />
      <kbd aria-hidden>/</kbd>
      {open && term && (
        <ul className="search-results" id={listId} role="listbox">
          {!pipe.data ? <li className="none">Searching…</li> : hits.length === 0 ? <li className="none">No stock or news matches “{q}”.</li> :
            hits.map((h: any, i: number) => (
              <li key={h.opportunity_id} role="option" id={`${listId}-${i}`} aria-selected={i === sel}>
                <a href={`/head/decision/${h.opportunity_id}`} aria-selected={i === sel} onMouseDown={(e) => { e.preventDefault(); go(i); }}>
                  <span><strong>{h.ticker}</strong> <span className="muted">{(titles[h.event_id] || "").slice(0, 46)}</span></span>
                  <span className="muted">{h.score ? Number(h.score).toFixed(0) : "—"}</span>
                </a>
              </li>
            ))}
        </ul>
      )}
    </div>
  );
}
