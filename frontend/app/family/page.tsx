"use client";
import Link from "next/link";
import Shell from "@/components/Shell";
import { AllocationBreakdown, ErrorNote, Kpis, Loading, Panel } from "@/components/ui";
import { EquityChart } from "@/components/charts";
import { usePoll } from "@/lib/usePoll";
import { pct, signClass, signedUsd, usd } from "@/lib/format";

/** Family — My Portfolio: what our share is worth, in plain words. */
export default function FamilyPortfolio() {
  const { data: d, error } = usePoll<any>("/api/family/me", 30000);
  const a = d?.allocation;
  return (
    <Shell title={d ? `${d.family.display_name} — my portfolio` : "My portfolio"} sub="Your family's equal one-fourteenth share of the family office's practice portfolio." allow={["FAMILY_VIEWER"]}>
      <ErrorNote error={error} />
      {!d || !a ? <Loading /> : (
        <div className="stack">
          <p className="callout">This is a practice (paper-trading) portfolio — no real money is invested. {d.basis}</p>
          <Kpis items={[
            { label: "What your share is worth", value: usd(a.current_value), raw: String(a.current_value), sub: `You started with ${usd(a.initial_allocation)}` },
            { label: "Gain or loss so far", value: <span className={signClass(a.pnl)}>{signedUsd(a.pnl)}</span>, raw: String(a.pnl) },
            { label: "Return", value: <span className={signClass(a.return)}>{Number(a.return) > 0 ? "+" : ""}{pct(a.return, 3)}</span> },
          ]} />
          <Panel title="Value over time" hint="dashed line = what you started with">
            <EquityChart points={d.equity_curve_share.map((p: any) => ({ t: p.t, equity: p.value }))} initial={Number(a.initial_allocation)} label="Your share" />
          </Panel>
          <Panel title="Where your share is">
            <AllocationBreakdown format={(v) => usd(v)} centre={String((a.holdings_share || []).length)} centreLabel={(a.holdings_share || []).length === 1 ? "holding" : "holdings"} items={[
              ...(a.holdings_share || []).map((h: any) => ({ label: h.ticker, value: Number(h.market_value_share || 0) })),
              { label: "Cash", value: Math.max(0, Number(a.current_value) - (a.holdings_share || []).reduce((x: number, h: any) => x + Number(h.market_value_share || 0), 0)), cash: true },
            ]} />
            {(a.holdings_share || []).length === 0 && <p className="note" style={{ marginTop: 14 }}>Your share is fully in cash right now. The current policy schedules exits before the market closes each day.</p>}
            <p style={{ marginTop: 14 }}><Link href="/family/activity">See what was bought and sold →</Link></p>
          </Panel>
        </div>
      )}
    </Shell>
  );
}
