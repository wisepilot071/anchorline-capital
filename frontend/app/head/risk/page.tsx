"use client";
import { useState } from "react";
import Shell from "@/components/Shell";
import { BarList, Drawer, ErrorNote, Icon, Loading, More, Panel, StateTag, Status, TabPanel, Table, Tabs, useTab } from "@/components/ui";
import { usePoll } from "@/lib/usePoll";
import { human, nyDate, qty, usd, when } from "@/lib/format";
import { emailOutcome, reason } from "@/lib/plain";
import type { Tone } from "@/lib/plain";

const TABS = ["overview", "rules", "email"] as const;
type Tab = (typeof TABS)[number];

export default function RiskControls() {
  const [tab, setTab] = useTab<Tab>(TABS, "overview");
  const risk = usePoll<any>("/api/head/risk", 15000);
  const ov = usePoll<any>(tab === "overview" ? "/api/head/overview" : null, 15000);
  const port = usePoll<any>(tab === "overview" ? "/api/head/portfolio" : null, 30000);
  const mail = usePoll<any>(tab !== "rules" ? "/api/head/email" : null, 20000);
  return (
    <Shell title="Risk & Controls" sub="The limits that protect the portfolio, the rules in force, and the instructions received by email." allow={["INVESTMENT_HEAD"]}>
      <Tabs label="Risk and controls sections" value={tab} onChange={setTab} tabs={[
        { id: "overview", label: "Risk Overview" }, { id: "rules", label: "Trading Rules" }, { id: "email", label: "Email Instructions" }]} />
      <ErrorNote error={risk.error} />
      {!risk.data ? <Loading /> : (
        <>
          {tab === "overview" && <TabPanel label="Risk Overview">{!ov.data || !port.data ? <Loading /> : <Overview r={risk.data} ov={ov.data} orders={port.data.orders} />}</TabPanel>}
          {tab === "rules" && <TabPanel label="Trading Rules"><Rules r={risk.data} /></TabPanel>}
          {tab === "email" && <TabPanel label="Email Instructions">{!mail.data ? <Loading /> : <Email m={mail.data} />}</TabPanel>}
        </>
      )}
    </Shell>
  );
}

function Overview({ r, ov, orders }: { r: any; ov: any; orders: any[] }) {
  const v = r.policy.values;
  const limit = Number(v.max_stock_exposure_pct);
  const s = r.summary;
  const equity = Number(s.equity || 0), cash = Number(s.cash || 0), reserve = Number(v.min_cash_reserve_usd || 0);
  const exp = (r.exposure || []).map((x: any) => ({ t: x.ticker, v: Number(x.exposure_pct || 0) }));
  const top = [...exp].sort((a, b) => b.v - a.v)[0];
  const over = exp.filter((x: any) => x.v > limit);
  const ref = ov.freshness?.reference_time;
  const dueToday = (ov.holdings || []).filter((h: any) => nyDate(h.exit_deadline_at) === nyDate(ref));
  const pendingFix = (orders || []).filter((o: any) => /SAFETY_REMEDIATION/.test(o.exit_reason || "") && o.state !== "FILLED" && o.state !== "CANCELED");
  const paused = !v.new_positions_enabled || r.safe_mode?.active;
  const checks: { tone: Tone; q: string; a: string }[] = [
    { tone: over.length ? "bad" : "ok", q: "Is every stock within its limit?",
      a: !exp.length ? `No open positions. Limit: ${limit}% of the portfolio per stock.` : over.length ? `${over.map((x: any) => `${x.t} at ${x.v.toFixed(1)}%`).join(", ")} above the ${limit}% limit. Reduction is automatic.` : `Yes. Largest is ${top.t} at ${top.v.toFixed(1)}% (limit ${limit}%).` },
    { tone: cash > 0 && cash >= reserve ? "ok" : "bad", q: "Is enough cash available?",
      a: `${usd(cash)} available (${equity ? ((cash / equity) * 100).toFixed(1) : "—"}% of the portfolio). Cash must stay positive${reserve ? ` and above the ${usd(reserve, 0)} reserve` : ""}.` },
    { tone: dueToday.length ? "warn" : "ok", q: "Are positions close to their exit deadline?",
      a: dueToday.length ? `${dueToday.map((h: any) => `${h.ticker} must be sold by ${when(h.exit_deadline_at, "ET")}`).join("; ")}. This happens automatically.` : (ov.holdings || []).length ? "No position is due today." : "No open positions." },
    { tone: paused ? "warn" : r.policy.version_number > 1 ? "info" : "ok", q: "Have trading conditions changed?",
      a: [r.safe_mode?.active ? "Safe mode is on — new purchases paused" : null, !v.new_positions_enabled ? "New positions are disabled by instruction" : null,
        r.policy.version_number > 1 ? `Rules updated to version ${r.policy.version_number} on ${when(r.policy.effective_at)}${r.policy.originating_email_id ? " by email" : ""}` : "Original rules in force"].filter(Boolean).join(". ") + "." },
    { tone: over.length || pendingFix.length ? "bad" : "ok", q: "Is anything waiting to be fixed?",
      a: pendingFix.length ? `${pendingFix.length} corrective sale${pendingFix.length > 1 ? "s" : ""} in progress.` : over.length ? "A corrective sale will be placed automatically." : "Nothing outstanding." },
  ];
  return (
    <div className="stack">
      <Panel title="At a glance">
        <ul className="checklist">
          {checks.map((c) => <li key={c.q}><Icon name={c.tone} label={c.tone === "ok" ? "fine" : c.tone === "bad" ? "needs attention" : "note"} /><div><div className="q">{c.q}</div><div className="a">{c.a}</div></div><span /></li>)}
        </ul>
      </Panel>
      <Panel title="Exposure per stock" hint={`marker = ${limit}% limit`}>
        <BarList rows={exp.map((x: any) => ({ label: <span className="mono">{x.t}</span>, value: x.v, tone: x.v > limit ? "over" as const : undefined }))} limit={limit} format={(n) => `${n.toFixed(1)}%`} empty="No open positions." />
        <More summary={`Recent risk decisions (${(r.risk_checks || []).length}) and capital reservations`}>
          <div><h3>Risk decisions</h3>
            <Table rows={r.risk_checks} empty="No risk checks yet." cols={[
              { h: "When", r: (x: any) => when(x.validation_timestamp) }, { h: "Stock", r: (x: any) => x.ticker }, { h: "Stage", r: (x: any) => human(x.stage) },
              { h: "Result", r: (x: any) => <Status tone={x.approved ? "ok" : "bad"}>{x.approved ? "Approved" : "Rejected"}</Status> },
              { h: "Shares", r: (x: any) => qty(x.approved_quantity), num: true }, { h: "Amount", r: (x: any) => usd(x.approved_notional), num: true },
              { h: "Cash after", r: (x: any) => usd(x.projected_cash_after), num: true },
              { h: "Why rejected", r: (x: any) => <span className="note">{(x.rejection_codes || []).map(reason).join("; ")}</span> }]} /></div>
          <div><h3>Capital reservations</h3>
            <Table rows={r.reservations} empty="None." cols={[
              { h: "Stock", r: (x: any) => x.ticker }, { h: "Amount", r: (x: any) => usd(x.amount), num: true },
              { h: "Status", r: (x: any) => <StateTag value={x.status} /> }, { h: "Released because", r: (x: any) => x.release_reason || "—" }]} />
            <p className="note">Cash is reserved the moment an order is approved, so two orders can never spend the same money.</p></div>
        </More>
      </Panel>
    </div>
  );
}

function Rules({ r }: { r: any }) {
  const v = r.policy.values;
  return (
    <div className="half">
      <Panel title="Permanent rules" hint="cannot be changed by email, AI or learning">
        <ul className="checklist">
          {[["Paper trading only", "Simulated money through Alpaca's paper account. There is no live-trading switch."],
            ["At most 10% in any one stock", "No instruction can raise this."],
            ["Sold within 3 trading sessions", "The buying day counts as day one."],
            ["Cash always stays positive", "Every order is checked before it is sent."],
            ["Every purchase starts from verified news", "No news event, no trade."]].map(([q, a]) => (
            <li key={q}><Icon name="ok" /><div><div className="q">{q}</div><div className="a">{a}</div></div><span /></li>
          ))}
        </ul>
      </Panel>
      <Panel title="Current rules" hint={`version ${r.policy.version_number} · since ${when(r.policy.effective_at)}`}>
        <dl className="kv">
          <dt>Most per stock</dt><dd className="num">{v.max_stock_exposure_pct}% of the portfolio</dd>
          <dt>Normal position size</dt><dd className="num">{v.entry_target_exposure_pct}%</dd>
          <dt>Cash reserve</dt><dd className="num">{usd(v.min_cash_reserve_usd, 0)}</dd>
          <dt>Longest holding</dt><dd>{v.max_holding_sessions} trading session{Number(v.max_holding_sessions) === 1 ? "" : "s"}</dd>
          <dt>New purchases</dt><dd><Status tone={v.new_positions_enabled ? "ok" : "warn"}>{v.new_positions_enabled ? "Allowed" : "Paused"}</Status></dd>
          <dt>Restricted stocks</dt><dd>{v.restricted_tickers?.join(", ") || "None"}</dd>
          <dt>Restricted sectors</dt><dd>{v.restricted_sectors?.join(", ") || "None"}</dd>
          <dt>Safe mode</dt><dd><Status tone={r.safe_mode?.active ? "warn" : "ok"}>{r.safe_mode?.active ? "On — new purchases paused" : "Off"}</Status></dd>
        </dl>
        <p className="note" style={{ marginTop: 14 }}>{r.policy.originating_email_id ? "Last changed by an authorised email instruction." : "Original settings."} Rules change only through authorised email.</p>
        <More summary={`Rule history (${(r.policy_versions || []).length} versions)`}>
          <Table rows={r.policy_versions} cols={[
            { h: "Version", r: (p: any) => p.version_number, num: true }, { h: "From", r: (p: any) => when(p.effective_at) },
            { h: "Per stock", r: (p: any) => `${p.values.max_stock_exposure_pct}%`, num: true }, { h: "Target", r: (p: any) => `${p.values.entry_target_exposure_pct}%`, num: true },
            { h: "Status", r: (p: any) => (p.is_active ? <Status tone="ok">In force</Status> : <span className="muted">Replaced</span>) },
            { h: "Source", r: (p: any) => (p.originating_email_id ? "Email" : "Initial setup") }]} />
        </More>
      </Panel>
    </div>
  );
}

function paramText(c: any): string {
  const p = c.parameters || {};
  const parts = Object.entries(p).map(([k, val]) => `${human(k)}: ${val}${k === "percent" ? "%" : ""}`);
  return `${human(c.command_type)}${parts.length ? ` — ${parts.join(", ")}` : ""}`;
}

function Email({ m }: { m: any }) {
  const [open, setOpen] = useState<string | null>(null);
  const [report, setReport] = useState<any | null>(null);
  const cmdsBy: Record<string, any[]> = {};
  (m.commands || []).forEach((c: any) => { (cmdsBy[c.email_id] ||= []).push(c); });
  const changeBy: Record<string, any> = {};
  (m.policy_changes || []).forEach((p: any) => { if (p.originating_email_id) changeBy[p.originating_email_id] = p; });
  const msgs = [...(m.messages || [])].sort((a, b) => (a.received_at < b.received_at ? 1 : -1));
  return (
    <div className="stack">
      <Panel title="Instructions received" hint="select one to see what happened">
        <p className="callout" style={{ marginBottom: 12 }}>Only the authorised address can change rules, and only when its email passes sender authentication. Email text is treated as untrusted and can never exceed the permanent rules.</p>
        {msgs.length === 0 ? <div className="empty">No emails received yet.</div> : (
          <div className="rows">
            {msgs.map((e) => {
              const out = emailOutcome(e.processing_state);
              const isOpen = open === e.email_id;
              const ch = changeBy[e.email_id];
              return (
                <div key={e.email_id}>
                  <button className="row" aria-expanded={isOpen} onClick={() => setOpen(isOpen ? null : e.email_id)}>
                    <div>
                      <div className="row-title"><Icon name="mail" size={14} />{e.subject || "(no subject)"}</div>
                      <div className="row-sub">{e.sender} · {when(e.received_at)} · {e.authenticated ? "sender verified" : "sender not verified"}</div>
                    </div>
                    <div className="row-end"><Status tone={out.tone}>{out.label}</Status></div>
                  </button>
                  {isOpen && (
                    <div className="tabpanel" style={{ padding: "4px 4px 18px" }}>
                      <dl className="kv">
                        <dt>Understood as</dt><dd>{(cmdsBy[e.email_id] || []).map(paramText).join("; ") || human(e.intent)}</dd>
                        {ch && <><dt>Change made</dt><dd>{(ch.changed_fields || []).map((f: string) => `${human(f)}: ${ch.previous_values?.[f]} → ${ch.new_values?.[f]}`).join("; ")}</dd>
                          <dt>Permanent rules</dt><dd>{ch.validation_results?.permanent_constraints === "RESPECTED" ? "Respected" : human(ch.validation_results?.permanent_constraints)}</dd></>}
                        {(e.auth_failure_reasons || []).length > 0 && <><dt>Why ignored</dt><dd>{e.auth_failure_reasons.map(human).join("; ")}</dd></>}
                        {(cmdsBy[e.email_id] || []).some((c) => (c.validation_errors || []).length) && <><dt>Problems</dt><dd>{(cmdsBy[e.email_id] || []).flatMap((c) => c.validation_errors || []).map(human).join("; ")}</dd></>}
                        <dt>Sender checks</dt><dd>SPF {e.auth_results?.spf || "—"} · DKIM {e.auth_results?.dkim || "—"} · DMARC {e.auth_results?.dmarc || "—"}</dd>
                      </dl>
                      <More summary="Original message">
                        <pre className="block">{e.body}</pre>
                      </More>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </Panel>
      <Panel title="Reports and replies sent" hint="the daily report goes out 30 minutes before the US open, every trading day">
        {(m.reports || []).length === 0 ? <div className="empty">No reports yet.</div> : (
          <div className="rows">
            {m.reports.map((r: any) => (
              <button key={r.report_id} className="row" onClick={() => setReport(r)}>
                <div>
                  <div className="row-title">{r.subject}</div>
                  <div className="row-sub">{human(r.report_type)} · {when(r.generated_at)} · {r.narrative_source === "TEMPLATE" ? "written from data" : "AI-written summary, fact-checked"}</div>
                </div>
                <div className="row-end"><Status tone={r.delivery_status === "SENT" ? "ok" : r.delivery_status === "FAILED" ? "bad" : "warn"}>{human(r.delivery_status)}{r.send_attempts > 1 ? ` · ${r.send_attempts} attempts` : ""}</Status></div>
              </button>
            ))}
          </div>
        )}
      </Panel>
      <Drawer open={!!report} onClose={() => setReport(null)} title={report?.subject || "Report"} sub={report ? `${human(report.report_type)} · ${when(report.generated_at)}${report.recipient ? " · to " + report.recipient : ""}` : undefined}>
        {report && <pre className="block" style={{ marginTop: 16, maxHeight: "none" }}>{report.body || "The public dashboard shows delivery status only. Message contents are private."}</pre>}
      </Drawer>
    </div>
  );
}
