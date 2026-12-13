"use client";
import Link from "next/link";
import Shell from "@/components/Shell";
import { ErrorNote, Icon, Kpis, Loading, Panel, Status } from "@/components/ui";
import { EquityChart } from "@/components/charts";
import { usePoll } from "@/lib/usePoll";
import { pct, signClass, signedUsd, usd } from "@/lib/format";

/** Mr Anand — Overview: how the money is doing, and whether anything needs his attention. */
export default function ExecutiveOverview() {
  const { data: d, error } = usePoll<any>("/api/executive/summary", 20000);
  return (
    <Shell title="Overview" sub="How the family office's paper portfolio is performing, in one page." allow={["EXECUTIVE_VIEWER", "INVESTMENT_HEAD"]}>
      <ErrorNote error={error} />
      {!d ? <Loading /> : (() => {
        const s = d.summary;
        const v = d.policy.values;
        const equity = Number(s.equity || 0), cash = Number(s.cash || 0);
        return (
          <div className="stack">
            {(d.safe_mode?.active || d.open_high_incidents > 0) && <div className="alerts">
              <div className="alert bad" role="alert"><Icon name="bad" />
                <div className="alert-body"><strong>{d.safe_mode?.active ? "New purchases are paused for safety." : `${d.open_high_incidents} serious issue(s) open.`}</strong> The investment head is reviewing. Existing positions are still closed on schedule.</div></div>
            </div>}
            <Kpis items={[
              { label: "Portfolio value", value: usd(equity), raw: String(s.equity), sub: `Started at ${usd(d.permanent_rules.initial_capital, 0)}` },
              { label: "Total return", value: <span className={signClass(s.total_return)}>{Number(s.total_return) > 0 ? "+" : ""}{pct(s.total_return)}</span>, raw: String(s.total_return), sub: <span className={signClass(s.total_pnl)}>{signedUsd(s.total_pnl)}</span> },
              { label: "Available cash", value: usd(cash), sub: equity ? `${((cash / equity) * 100).toFixed(1)}% of the portfolio` : "" },
              { label: "Completed trades", value: `${s.trade_stats.completed_trades} of ${s.trade_stats.target}`, sub: "Only genuine opportunities" },
            ]} />
            <div className="split rev">
              <Panel title="Portfolio value" hint="dashed line = starting value"><EquityChart points={d.equity_curve} initial={Number(d.permanent_rules.initial_capital)} /></Panel>
              <Panel title="Safeguards">
                <ul className="checklist">
                  <li><Icon name="ok" /><div><div className="q">Simulated money only</div><div className="a">Alpaca paper trading — no real funds can be used.</div></div><span /></li>
                  <li><Icon name="ok" /><div><div className="q">At most {v.max_stock_exposure_pct}% in any one stock</div><div className="a">Permanent ceiling 10%.</div></div><span /></li>
                  <li><Icon name="ok" /><div><div className="q">Every position sold within {v.max_holding_sessions} trading sessions</div><div className="a">{d.holdings.length ? `${d.holdings.length} position(s) open now.` : "Fully in cash now."}</div></div><span /></li>
                  <li><Icon name={d.safe_mode?.active ? "warn" : "ok"} /><div><div className="q">New purchases</div><div className="a">{d.safe_mode?.active ? "Paused (safe mode)." : v.new_positions_enabled ? "Allowed when verified news supports them." : "Paused by instruction."}</div></div><span /></li>
                </ul>
                <p style={{ marginTop: 12 }}><Link href="/executive/performance">See performance details →</Link></p>
              </Panel>
            </div>
          </div>
        );
      })()}
    </Shell>
  );
}
