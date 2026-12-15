"use client";
import { Company } from "@/components/Company";
import Shell from "@/components/Shell";
import { Delta, ErrorNote, Loading, More, Panel } from "@/components/ui";
import { usePoll } from "@/lib/usePoll";
import { pct, signClass, signedUsd, when } from "@/lib/format";
import { exitReason } from "@/lib/plain";

/** Family — Investment Activity: each completed trade and its effect on our share. */
export default function FamilyActivity() {
  const { data: d, error } = usePoll<any>("/api/family/me", 30000);
  return (
    <Shell title="Investment activity" sub="Each completed investment and what it meant for your family's share." allow={["FAMILY_VIEWER"]}>
      <ErrorNote error={error} />
      {!d ? <Loading /> : (
        <div className="stack">
          <Panel title="Completed investments" hint="newest first">
            {d.recent_trades.length === 0 ? <div className="empty">No investments completed yet.</div> : (
              <div className="rows">
                {d.recent_trades.map((t: any, i: number) => (
                  <div key={i} className="row">
                    <div><div className="row-title"><Company symbol={t.ticker} />{Number(t.pnl_share) >= 0 ? "Sold at a gain" : "Sold at a loss"}</div>
                      <div className="row-sub">{when(t.exit_at, "ET")} · {exitReason(t.exit_reason)}</div></div>
                    <div className="row-end"><span className={`figure ${signClass(t.pnl_share)}`}>{signedUsd(t.pnl_share)}</span><span style={{ display: "inline-flex", gap: 6, alignItems: "center" }}><Delta v={t.return} digits={3} /><span className="note">on the trade</span></span></div>
                  </div>
                ))}
              </div>
            )}
          </Panel>
          <More summary="How investments are chosen">
            <p className="small">The system reads financial news, buys only when a story is confirmed by trusted independent sources, and never puts more than a tenth of the portfolio into one company. The current policy schedules exits before the market closes each day. The figure shown is your family's one-fourteenth share of each result.</p>
          </More>
        </div>
      )}
    </Shell>
  );
}
