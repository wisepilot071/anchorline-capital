"use client";
import { Company } from "@/components/Company";
import Shell from "@/components/Shell";
import { BarList, Delta, ErrorNote, Icon, Loading, More, Panel, StateTag, Status, TabPanel, Table, Tabs, useTab } from "@/components/ui";
import { DrawdownChart, RealizedPnLChart } from "@/components/charts";
import { DecisionDrawer, useDrawer } from "@/components/DecisionDetail";
import { usePoll } from "@/lib/usePoll";
import { day, human, pct, qty, signClass, signedUsd, usd, when } from "@/lib/format";
import { exitReason } from "@/lib/plain";
import { oppByPosition } from "@/lib/derive";

const TABS = ["holdings", "history", "allocations"] as const;
type Tab = (typeof TABS)[number];

export default function Portfolio() {
  const [tab, setTab] = useTab<Tab>(TABS, "holdings");
  const { data: d, error } = usePoll<any>("/api/head/portfolio", 15000);
  const fam = usePoll<any>(tab === "allocations" ? "/api/families" : null, 30000);
  const risk = usePoll<any>(tab === "allocations" ? "/api/head/risk" : null, 30000);
  const drawer = useDrawer();
  return (
    <Shell title="Portfolio" sub="What we hold, what we have traded, and how the portfolio is divided." allow={["INVESTMENT_HEAD"]}>
      <Tabs label="Portfolio sections" value={tab} onChange={setTab} tabs={[
        { id: "holdings", label: "Holdings" }, { id: "history", label: "Trade History" }, { id: "allocations", label: "Allocations" }]} />
      <ErrorNote error={error} />
      {!d ? <Loading /> : (
        <>
          {tab === "holdings" && <TabPanel label="Holdings"><Holdings d={d} onInspect={drawer.open} /></TabPanel>}
          {tab === "history" && <TabPanel label="Trade History"><History d={d} onInspect={drawer.open} /></TabPanel>}
          {tab === "allocations" && <TabPanel label="Allocations"><Allocations d={d} fam={fam.data} limit={risk.data ? Number(risk.data.policy.values.max_stock_exposure_pct) : undefined} /></TabPanel>}
        </>
      )}
      <DecisionDrawer id={drawer.sel?.id || null} ticker={drawer.sel?.ticker} onClose={drawer.close} />
    </Shell>
  );
}

function Holdings({ d, onInspect }: { d: any; onInspect: (id: string, t?: string) => void }) {
  const equity = Number(d.summary.equity || 0);
  return (
    <div className="stack">
      <Panel title="Open positions" hint={`${d.holdings.length} open · exit times follow the active holding limit and exchange calendar`}>
        {d.holdings.length === 0 ? <div className="empty">No open positions — the portfolio is fully in cash.</div> : (
          <div className="rows">
            {d.holdings.map((h: any) => (
              <button key={h.position_id || h.ticker} className="row" onClick={() => h.opportunity_id && onInspect(h.opportunity_id, h.ticker)}>
                <div>
                  <div className="row-title"><Company symbol={h.ticker} />{qty(h.quantity)} shares · {usd(h.latest_price)} per share · {usd(h.market_value)} total</div>
                  <div className="row-sub">Price as of {when(h.latest_price_at)}</div>
                  <div className="row-sub">Bought at {usd(h.average_entry_price)} on {day(h.entry_session)} · scheduled exit starts {when(h.exit_deadline_at, "ET")} · {equity ? ((Number(h.market_value) / equity) * 100).toFixed(1) : "—"}% of portfolio</div>
                </div>
                <div className="row-end"><span className={`figure ${signClass(h.unrealized_pnl)}`}>{signedUsd(h.unrealized_pnl)}</span><span className="note">{!h.opportunity_id ? "Manual entry" : h.thesis_status === "THESIS_VALID" ? "reason still holds" : h.thesis_status ? human(h.thesis_status).toLowerCase() : "not yet realised"}{h.reconciliation_status && h.reconciliation_status !== "RECONCILED" ? ` · ${human(h.reconciliation_status).toLowerCase()}` : ""}</span></div>
              </button>
            ))}
          </div>
        )}
        <More summary="Broker orders and share lots">
          <div><h3>Orders</h3>
            <Table rows={d.orders} empty="No orders." cols={[
              { h: "Created", r: (o: any) => when(o.created_at) }, { h: "Stock", r: (o: any) => <Company symbol={o.ticker} /> },
              { h: "Order", r: (o: any) => `${o.side?.toUpperCase() === "BUY" ? "Buy" : "Sell"} · ${human(o.purpose)}` }, { h: "Shares", r: (o: any) => qty(o.quantity), num: true },
              { h: "Type", r: (o: any) => human(o.order_type) }, { h: "Status", r: (o: any) => <StateTag value={o.state} /> },
              { h: "Exit reason", r: (o: any) => (o.exit_reason ? exitReason(o.exit_reason) : "—") }]} /></div>
          <div><h3>Share lots (first in, first out)</h3>
            <Table rows={d.lots} empty="No lots." cols={[
              { h: "Opened", r: (l: any) => when(l.opened_at, "ET") }, { h: "Bought", r: (l: any) => qty(l.quantity_original), num: true },
              { h: "Still held", r: (l: any) => qty(l.quantity_remaining), num: true }, { h: "Price", r: (l: any) => usd(l.price), num: true }]} /></div>
          <div><h3>Lot closures</h3>
            <Table rows={d.lot_closures} empty="No closures." cols={[
              { h: "Shares", r: (c: any) => qty(c.quantity), num: true }, { h: "Bought at", r: (c: any) => usd(c.open_price), num: true },
              { h: "Sold at", r: (c: any) => usd(c.close_price), num: true }, { h: "Result", r: (c: any) => <span className={signClass(c.realized_pnl)}>{signedUsd(c.realized_pnl)}</span>, num: true }]} /></div>
        </More>
      </Panel>
    </div>
  );
}

function History({ d, onInspect }: { d: any; onInspect: (id: string, t?: string) => void }) {
  const ts = d.trade_stats;
  const map = oppByPosition(d.orders);
  const trades = [...d.trades].sort((a: any, b: any) => (a.exit_at < b.exit_at ? 1 : -1));
  return (
    <div className="stack">
      <Panel title="Results" hint={`${ts.completed_trades} of ${ts.target} target trades`}>
        <p style={{ marginBottom: 14 }}>
          Realised result <strong className={signClass(ts.realized_pnl)}>{signedUsd(ts.realized_pnl)}</strong> · {ts.wins} gain{ts.wins === 1 ? "" : "s"}, {ts.losses} loss{ts.losses === 1 ? "" : "es"} · average {pct(ts.average_return, 3)} per trade
        </p>
        <RealizedPnLChart series={ts.realized_series} />
        {ts.progress_note && <p className="note" style={{ marginTop: 8 }}>{ts.progress_note}</p>}
      </Panel>
      <Panel title="Completed trades" hint="select a trade for its full story">
        {trades.length === 0 ? <div className="empty">No completed trades yet. A trade counts only after it is fully sold.</div> : (
          <div className="rows">
            {trades.map((t: any) => (
              <button key={t.trade_id} className="row" onClick={() => map[t.position_id] && onInspect(map[t.position_id], t.ticker)}>
                <div>
                  <div className="row-title"><Company symbol={t.ticker} />{qty(t.quantity)} shares · {usd(t.avg_entry_price)} → {usd(t.avg_exit_price)}</div>
                  <div className="row-sub">Held {t.holding_sessions} session{t.holding_sessions === 1 ? "" : "s"} · sold {when(t.exit_at, "ET")} · {exitReason(t.exit_reason)}</div>
                </div>
                <div className="row-end"><span className={`figure ${signClass(t.realized_pnl)}`}>{signedUsd(t.realized_pnl)}</span><span style={{ display: "inline-flex", gap: 6, alignItems: "center" }}><Delta v={t.realized_return} digits={3} /></span></div>
              </button>
            ))}
          </div>
        )}
        <More summary="Drawdown">
          <DrawdownChart series={d.drawdown.series} />
          <p className="note">Largest fall from a previous high: {pct(d.summary.drawdown, 3)}.</p>
        </More>
      </Panel>
    </div>
  );
}

function Allocations({ d, fam, limit }: { d: any; fam: any; limit?: number }) {
  const equity = Number(d.summary.equity || 0);
  const cash = Number(d.summary.cash || 0);
  const rows = d.holdings.map((h: any) => ({ label: <span className="mono">{h.ticker}</span>, value: equity ? (Number(h.market_value) / equity) * 100 : 0 }));
  return (
    <div className="stack">
      <Panel title="How the portfolio is divided" hint={limit !== undefined ? `marker = ${limit}% per-stock limit` : undefined}>
        <BarList rows={[...rows.map((r: any) => ({ ...r, tone: limit !== undefined && r.value > limit ? "over" as const : undefined })), { label: <span className="small">Cash</span>, value: equity ? (cash / equity) * 100 : 0, tone: "neutral" as const }]}
          max={100} limit={limit} format={(v) => `${v.toFixed(1)}%`} />
      </Panel>
      <Panel title="Family allocations" hint={fam ? undefined : "loading"}>
        {!fam ? <div className="skeleton" /> : (
          <>
            <p className="note" style={{ marginBottom: 12 }}>{fam.basis} <Status tone={fam.sum_validated ? "ok" : "bad"}>{fam.sum_validated ? "Shares add up exactly" : "Shares do not add up"}</Status></p>
            <Table rows={fam.families} cols={[
              { h: "Family", r: (f: any) => f.display_name }, { h: "Share", r: (f: any) => f.allocation_fraction, num: true },
              { h: "Started with", r: (f: any) => usd(f.initial_allocation), num: true }, { h: "Value now", r: (f: any) => usd(f.current_value), num: true },
              { h: "Change", r: (f: any) => <span className={signClass(f.pnl)}>{signedUsd(f.pnl)}</span>, num: true },
              { h: "Return", r: (f: any) => <span className={signClass(f.return)}>{pct(f.return, 3)}</span>, num: true }]} />
            <p className="note" style={{ marginTop: 10 }}><Icon name="info" size={13} /> Choose a representative family under “Viewing as” to see its share of the paper portfolio.</p>
          </>
        )}
      </Panel>
    </div>
  );
}
