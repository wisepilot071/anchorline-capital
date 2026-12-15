import { Company } from "./Company";
import { qty, signClass, signedUsd, usd, when } from "@/lib/format";

export function HoldingStrip({ holdings }: { holdings: any[] }) {
  if (!holdings?.length) return null;
  return <section aria-label="Open holdings" className="holding-strip">
    {holdings.map(h => <article key={h.position_id}>
      <div><strong><Company symbol={h.ticker} />{h.ticker === "JPM" && " JPMorgan Chase"}</strong>
        <small>{h.opportunity_id ? "AI entry" : "Manual entry"} · {qty(h.quantity)} shares at {usd(h.average_entry_price)}</small>
        {h.average_entry_price && <small>−10% stop {usd(Number(h.average_entry_price)*0.9)} · +10% target {usd(Number(h.average_entry_price)*1.1)}</small>}</div>
      <div><small>Latest share price</small><strong>{usd(h.latest_price)}</strong>
        <small>{h.latest_price_at ? when(h.latest_price_at) : "Awaiting price"}</small></div>
      <div><small>Market value</small><strong>{usd(h.market_value)}</strong></div>
      <div><small>Unrealized P&amp;L</small><strong className={signClass(h.unrealized_pnl)}>{signedUsd(h.unrealized_pnl)}</strong></div>
    </article>)}
  </section>;
}
