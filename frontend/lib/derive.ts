/** Small derivations shared by several screens. Pure functions over API payloads; no invented data. */
import { nyDate, qty, signedUsd, when } from "./format";
import { exitReason } from "./plain";

/** position_id -> opportunity_id, from order intents (trades reference positions, the inspector takes opportunities). */
export function oppByPosition(orders: any[] | undefined): Record<string, string> {
  const m: Record<string, string> = {};
  (orders || []).forEach((o) => { if (o.position_id && o.opportunity_id) m[o.position_id] = o.opportunity_id; });
  return m;
}

export interface Activity { at: string; kind: "buy" | "sell"; ticker: string; text: string; detail: string; tone: "gain" | "loss" | ""; opportunityId?: string }

/** Filled buys and sells, newest first, in plain language. */
export function recentActivity(orders: any[] | undefined, trades: any[] | undefined, limit = 6): Activity[] {
  const byPos: Record<string, any> = {};
  (trades || []).forEach((t) => { byPos[t.position_id] = t; });
  return (orders || [])
    .filter((o) => o.state === "FILLED")
    .map((o) => {
      const at = o.updated_at || o.submitted_at || o.created_at;
      if (o.purpose === "EXIT") {
        const t = byPos[o.position_id];
        return { at, kind: "sell" as const, ticker: o.ticker, text: `Sold ${qty(o.quantity)} shares`,
          detail: t ? `${signedUsd(t.realized_pnl)} · ${exitReason(t.exit_reason)}` : "Exit filled",
          tone: t ? (Number(t.realized_pnl) > 0 ? "gain" as const : Number(t.realized_pnl) < 0 ? "loss" as const : "" as const) : "" as const, opportunityId: o.opportunity_id };
      }
      return { at, kind: "buy" as const, ticker: o.ticker, text: `Bought ${qty(o.quantity)} shares`, detail: o.opportunity_id ? "Opened on verified news" : "Manual paper entry", tone: "" as const, opportunityId: o.opportunity_id };
    })
    .sort((a, b) => (a.at < b.at ? 1 : -1))
    .slice(0, limit);
}

/** What the AI did on the reference trading day (simulation clock in SIMULATION, real clock in PAPER). */
export function todaySummary(refIso: string | undefined, intel: any, pipeline: any, orders: any[] | undefined) {
  const day = nyDate(refIso);
  const onDay = (iso?: string | null) => !!iso && nyDate(iso) === day;
  const events = (intel?.events || []).filter((e: any) => onDay(e.first_seen_at));
  const verified = events.filter((e: any) => e.verification_state === "VERIFIED").length;
  const articles = (intel?.articles || []).filter((a: any) => onDay(a.discovered_at)).length;
  const opps = (pipeline?.opportunities || []).filter((o: any) => onDay(o.updated_at));
  const buys = (orders || []).filter((o: any) => o.state === "FILLED" && o.purpose === "ENTRY" && onDay(o.updated_at)).length;
  const sells = (orders || []).filter((o: any) => o.state === "FILLED" && o.purpose === "EXIT" && onDay(o.updated_at)).length;
  const lastEvent = [...(intel?.events || [])].sort((a: any, b: any) => (a.first_seen_at < b.first_seen_at ? 1 : -1))[0];
  return { day, articles, events: events.length, verified, analysed: opps.length, buys, sells, lastEvent: lastEvent ? `${lastEvent.ticker} · ${when(lastEvent.first_seen_at)}` : null };
}
