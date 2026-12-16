"use client";
import { PaperBudget } from "@/components/PaperBudget";
import { MarketWindow } from "@/components/MarketWindow";
import { HoldingStrip } from "@/components/HoldingStrip";
import { Company } from "@/components/Company";
import Link from "next/link";
import Shell from "@/components/Shell";
import { AllocationBreakdown, BarList, ErrorNote, Icon, Kpis, Loading, Panel } from "@/components/ui";
import { EquityChart } from "@/components/charts";
import { DecisionDrawer, useDrawer } from "@/components/DecisionDetail";
import { usePoll } from "@/lib/usePoll";
import { nyDate, nyDay, pct, signClass, signedUsd, usd, when } from "@/lib/format";
import { recentActivity, todaySummary } from "@/lib/derive";

export default function Overview() {
  const { data: d, error } = usePoll<any>("/api/head/overview", 15000);
  const port = usePoll<any>("/api/head/portfolio", 30000);
  const system = usePoll<any>("/api/head/system",30000);
  const pipe = usePoll<any>("/api/head/pipeline", 30000);
  const intel = usePoll<any>("/api/head/intelligence", 60000);
  const mail = usePoll<any>("/api/head/email", 60000);
  const drawer = useDrawer();

  return (
    <Shell title="Overview" sub="Where the portfolio stands and what needs your attention." allow={["INVESTMENT_HEAD"]}>
      <ErrorNote error={error} />
      {!d ? <Loading /> : (() => {
        const s = d.summary;
        const equity = Number(s.equity || 0);
        const cash = Number(s.cash || 0);
        const limit = Number(d.policy.values.max_stock_exposure_pct);
        const ref = d.freshness?.reference_time;
        const alerts = buildAlerts(d, mail.data, ref, limit);
        const activity = recentActivity(port.data?.orders, port.data?.trades);
        const today = todaySummary(ref, intel.data, pipe.data, port.data?.orders);
        return (
          <div className="stack">
            {alerts.length > 0 && <div className="alerts" role="region" aria-label="Needs attention">
              {alerts.map((a, i) => (
                <div key={i} className={`alert ${a.tone}`} role={a.tone === "bad" ? "alert" : undefined}>
                  <Icon name={a.tone === "bad" ? "bad" : a.tone === "info" ? "info" : "warn"} />
                  <div className="alert-body"><strong>{a.title}</strong> {a.text}</div>
                  <Link href={a.href}>{a.cta} →</Link>
                </div>
              ))}
            </div>}

            <section aria-label="Total portfolio value">
              <div className="overline">Total portfolio value</div>
              <div className="hero">
                <span className="hero-value">{usd(equity)}</span>
                <span className={`delta ${Number(s.total_pnl) > 0 ? "up" : Number(s.total_pnl) < 0 ? "down" : "flat"}`}>{signedUsd(s.total_pnl)} ({Number(s.total_return) > 0 ? "+" : Number(s.total_return) < 0 ? "−" : ""}{Math.abs(Number(s.total_return || 0) * 100).toFixed(2)}%)</span>
                <span className="note">since the start ({usd(s.initial_capital, 0)})</span>
              </div>
            </section>
            <HoldingStrip holdings={d.holdings} />
            <MarketWindow market={pipe.data?.market} inspect={drawer.open} />

            <PaperBudget system={system.data} enabled={d.policy.values.new_positions_enabled} market={pipe.data?.market} opportunities={pipe.data?.opportunities||[]} cash={cash} orders={port.data?.orders||[]} holdings={d.holdings||[]} />
            <div className="split">
              <Panel title="Performance" action={<span className="legend-inline"><span className="ln" style={{ background: "#338ced" }} aria-hidden />Portfolio <span className="ln" style={{ background: "transparent", borderTop: "2px dashed #8b96a8" }} aria-hidden />Starting value</span>}>
                <EquityChart points={d.equity_curve} initial={Number(s.initial_capital)} height={300} />
              </Panel>
              <Panel title="Allocation" action={<Link href="/head/portfolio?tab=allocations">By stock →</Link>}>
                <AllocationBreakdown format={(v) => usd(v, 0)} centre={String((d.holdings || []).length)} centreLabel={(d.holdings || []).length === 1 ? "holding" : "holdings"} items={[
                  ...(d.holdings || []).map((h: any) => ({ label: h.ticker, value: Number(h.market_value || 0) })),
                  { label: "Cash", value: cash, cash: true },
                ]} />
                {(d.holdings || []).length === 0 && <p className="note" style={{ marginTop: 12 }}>All in cash — no open positions right now.</p>}
                {(d.exposure || []).length > 0 && <div style={{ marginTop: 18 }}>
                  <BarList rows={(d.exposure || []).map((x: any) => ({ label: <span className="mono">{x.ticker}</span>, value: Number(x.exposure_pct || 0), tone: Number(x.exposure_pct) > limit ? "over" as const : undefined }))}
                    limit={limit} format={(v) => `${v.toFixed(1)}%`} />
                  <p className="note" style={{ marginTop: 10 }}>Share of portfolio per stock · marker = {limit}% limit</p>
                </div>}
                <div className="subbox">
                  <div><div className="overline">Available cash</div><div className="v">{usd(cash)}</div></div>
                  <div style={{ textAlign: "right" }}><Link href="/head/portfolio?tab=allocations">Details →</Link>
                    <div className="note">{equity ? `${((cash / equity) * 100).toFixed(1)}% of the portfolio` : ""}{s.reconciled ? " · matches the broker" : ""}</div></div>
                </div>
              </Panel>
            </div>

            <Kpis items={[
              { label: "Total return", value: <span className={signClass(s.total_return)}>{Number(s.total_return) > 0 ? "+" : ""}{pct(s.total_return)}</span>, raw: String(s.total_return), sub: <span className={signClass(s.total_pnl)}>{signedUsd(s.total_pnl)} since the start</span> },
              { label: "Open positions", value: String((d.holdings || []).length), sub: `Max ${limit}% of the portfolio per stock` },
              { label: "Completed trades", value: `${s.trade_stats.completed_trades} of ${s.trade_stats.target}`, sub: "Genuine opportunities only — never forced" },
            ]} />

            <div className="half">
              <Panel title="Recent activity" action={<Link href="/head/portfolio?tab=history">All trades →</Link>}>
                {activity.length === 0 ? <div className="empty">No trades yet.</div> : (
                  <div className="rows">
                    {activity.map((a, i) => (
                      <button key={i} className="row" onClick={() => a.opportunityId && drawer.open(a.opportunityId, a.ticker)} aria-label={`${a.text} ${a.ticker}, open decision trail`}>
                        <div>
                          <div className="row-title"><Icon name={a.kind} size={14} /><Company symbol={a.ticker} />{a.text}</div>
                          <div className={`row-sub ${a.tone}`}>{a.detail}</div>
                        </div>
                        <div className="row-end"><span className="note">{when(a.at, "ET")}</span></div>
                      </button>
                    ))}
                  </div>
                )}
              </Panel>
              <Panel title="Today's intelligence" hint={nyDay(ref)}>
                {!intel.data || !pipe.data ? <div className="skeleton" style={{ height: 140 }} /> : (
                  <>
                    <ul className="feed">
                      <li><Icon name="spark" /><div>{today.articles} news article{today.articles === 1 ? "" : "s"} collected</div><span /></li>
                      <li><Icon name="ok" /><div>{today.events} financial event{today.events === 1 ? "" : "s"} detected · {today.verified} verified</div><span /></li>
                      <li><Icon name="info" /><div>{today.analysed} opportunit{today.analysed === 1 ? "y" : "ies"} assessed</div><span /></li>
                      <li><Icon name="buy" /><div>{today.buys} bought · {today.sells} sold</div><span /></li>
                    </ul>
                    {today.events === 0 && <p className="note" style={{ marginTop: 6 }}>No new verified news on {nyDay(ref)}. Nothing is bought without a verified event.{today.lastEvent ? ` Last event: ${today.lastEvent}.` : ""}</p>}
                    <p style={{ marginTop: 12 }}><Link href="/head/intelligence">Open Intelligence →</Link></p>
                  </>
                )}
              </Panel>
            </div>
          </div>
        );
      })()}
      <DecisionDrawer id={drawer.sel?.id || null} ticker={drawer.sel?.ticker} onClose={drawer.close} />
    </Shell>
  );
}

type Alert = { tone: "bad" | "warn" | "info"; title: string; text: string; href: string; cta: string };
/** Contextual alerts: shown only when relevant, never as permanent widgets. */
function buildAlerts(d: any, mail: any, ref: string | undefined, limit: number): Alert[] {
  const out: Alert[] = [];
  if (d.safe_mode?.active) out.push({ tone: "bad", title: "New purchases are paused (safe mode).", text: `${Object.values(d.safe_mode.reasons || {}).map((r: any) => r.description).join("; ")}. Exits continue as normal.`, href: "/head/system", cta: "System" });
  const inc = d.incidents || [];
  const serious = inc.filter((i: any) => /HIGH|CRITICAL/.test(i.severity));
  if (serious.length) out.push({ tone: "bad", title: `${serious.length} serious issue${serious.length > 1 ? "s" : ""} open.`, text: serious.map((i: any) => i.description).slice(0, 2).join("; "), href: "/head/system", cta: "Review" });
  else if (inc.length) out.push({ tone: "warn", title: `${inc.length} minor issue${inc.length > 1 ? "s" : ""} open.`, text: inc.map((i: any) => i.description).slice(0, 2).join("; "), href: "/head/system", cta: "Review" });
  const over = (d.exposure || []).filter((x: any) => Number(x.exposure_pct) > limit);
  if (over.length) out.push({ tone: "bad", title: "Exposure above the limit.", text: `${over.map((x: any) => `${x.ticker} ${Number(x.exposure_pct).toFixed(1)}%`).join(", ")} vs ${limit}%. Reduction is automatic.`, href: "/head/risk", cta: "Risk" });
  const due = (d.holdings || []).filter((h: any) => h.exit_deadline_at && nyDate(h.exit_deadline_at) === nyDate(ref));
  if (due.length) out.push({ tone: "info", title: `${due.length} position${due.length > 1 ? "s" : ""} must be sold today.`, text: due.map((h: any) => `${h.ticker} by ${when(h.exit_deadline_at, "ET")}`).join(", ") + ".", href: "/head/portfolio", cta: "Holdings" });
  if (d.summary && d.summary.reconciled === false) out.push({ tone: "warn", title: "Portfolio not yet matched with the broker.", text: "New purchases in affected stocks wait until it is.", href: "/head/system", cta: "System" });
  const recent = (mail?.policy_changes || []).filter((p: any) => p.application_status === "APPLIED" && ref && new Date(ref).getTime() - new Date(p.created_at).getTime() < 24 * 3600 * 1000);
  if (recent.length) out.push({ tone: "info", title: "Trading rules changed by email.", text: recent.map((p: any) => (p.changed_fields || []).join(", ").replace(/_/g, " ")).join("; ") + ".", href: "/head/risk?tab=email", cta: "See change" });
  return out;
}
