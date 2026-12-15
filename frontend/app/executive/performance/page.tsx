"use client";
import { Company } from "@/components/Company";
import Shell from "@/components/Shell";
import { Delta, ErrorNote, Loading, More, Panel, Status, Table } from "@/components/ui";
import { usePoll } from "@/lib/usePoll";
import { day, pct, signClass, signedUsd, usd, when } from "@/lib/format";
import { exitReason } from "@/lib/plain";

/** Mr Anand — Performance: results trade by trade, risk taken, costs and reports. */
export default function ExecutivePerformance() {
  const { data: d, error } = usePoll<any>("/api/executive/summary", 20000);
  return (
    <Shell title="Performance" sub="Results of each completed trade, the risk taken, and what running the system cost." allow={["EXECUTIVE_VIEWER", "INVESTMENT_HEAD"]}>
      <ErrorNote error={error} />
      {!d ? <Loading /> : (() => {
        const ts = d.summary.trade_stats;
        return (
          <div className="stack">
            <Panel title="Completed trades" hint={`${ts.completed_trades} of ${ts.target} target · ${ts.wins ?? 0} gain(s), ${ts.losses ?? 0} loss(es)`}>
              {d.recent_trades.length === 0 ? <div className="empty">No completed trades yet.</div> : (
                <div className="rows">
                  {d.recent_trades.map((t: any) => (
                    <div key={t.trade_id} className="row">
                      <div><div className="row-title"><Company symbol={t.ticker} />Held {t.holding_sessions} session{t.holding_sessions === 1 ? "" : "s"}</div>
                        <div className="row-sub">Sold {when(t.exit_at, "ET")} · {exitReason(t.exit_reason)}</div></div>
                      <div className="row-end"><span className={`figure ${signClass(t.realized_pnl)}`}>{signedUsd(t.realized_pnl)}</span><span style={{ display: "inline-flex", gap: 6, alignItems: "center" }}><Delta v={t.realized_return} digits={3} /></span></div>
                    </div>
                  ))}
                </div>
              )}
            </Panel>
            <div className="half">
              <Panel title="Risk taken">
                <dl className="kv">
                  <dt>Largest fall from a high</dt><dd className="num">{pct(d.summary.drawdown, 3)}</dd>
                  <dt>Positions open now</dt><dd>{d.holdings.length}</dd>
                  <dt>Serious issues open</dt><dd>{d.open_high_incidents ? <Status tone="bad">{d.open_high_incidents}</Status> : <Status tone="ok">None</Status>}</dd>
                  <dt>Running cost today</dt><dd className="num">{usd(d.cost_today.known_cost_usd, 2)}{d.cost_today.total_is_complete ? "" : " + items of unknown cost"}</dd>
                </dl>
              </Panel>
              <Panel title="Daily reports" hint="emailed before each US market open">
                <Table rows={d.reports} empty="No reports yet." cols={[
                  { h: "Day", r: (r: any) => day(r.date) },
                  { h: "Delivery", r: (r: any) => <Status tone={r.status === "SENT" ? "ok" : r.status === "FAILED" ? "bad" : "warn"}>{r.status === "SENT" ? "Sent" : r.status === "FAILED" ? "Failed" : "Pending"}</Status> }]} />
              </Panel>
            </div>
            <More summary="How these numbers are calculated">
              <p className="note">Values come from the broker's paper account and are reconciled with Anchorline's own records. Returns are after the simulated execution price; running costs count only items with a known price — unknown costs are flagged, never treated as zero.</p>
            </More>
          </div>
        );
      })()}
    </Shell>
  );
}
