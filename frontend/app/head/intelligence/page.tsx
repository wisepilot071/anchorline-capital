"use client";
import { useState } from "react";
import Shell from "@/components/Shell";
import { BarList, ErrorNote, Icon, Loading, More, Panel, StateTag, Status, TabPanel, Table, Tabs, useTab } from "@/components/ui";
import { EventPerformanceChart, SourceReliabilityChart } from "@/components/charts";
import { DecisionDrawer, useDrawer } from "@/components/DecisionDetail";
import { usePoll } from "@/lib/usePoll";
import { human, pct, when } from "@/lib/format";
import { decisionStatus, eventType, reason, strength, verificationStatus } from "@/lib/plain";

const TABS = ["news", "decisions", "learning"] as const;
type Tab = (typeof TABS)[number];

export default function Intelligence() {
  const [tab, setTab] = useTab<Tab>(TABS, "news");
  const intel = usePoll<any>("/api/head/intelligence", 30000);
  const pipe = usePoll<any>("/api/head/pipeline", 20000);
  const learn = usePoll<any>(tab === "learning" ? "/api/head/learning" : null, 60000);
  const drawer = useDrawer();
  const oppByEvent: Record<string, any> = {};
  (pipe.data?.opportunities || []).forEach((o: any) => { oppByEvent[o.event_id] = o; });
  const eventById: Record<string, any> = {};
  (intel.data?.events || []).forEach((e: any) => { eventById[e.event_id] = e; });

  return (
    <Shell title="Intelligence" sub="The news the system found, what it decided, and what it has learned from results." allow={["INVESTMENT_HEAD"]}>
      <Tabs label="Intelligence sections" value={tab} onChange={setTab} tabs={[
        { id: "news", label: "News & Opportunities" }, { id: "decisions", label: "AI Decisions" }, { id: "learning", label: "Learning" }]} />
      {tab === "news" && <TabPanel label="News & Opportunities">
        <ErrorNote error={intel.error} />
        {!intel.data ? <Loading /> : <News events={intel.data.events} articles={intel.data.articles} oppByEvent={oppByEvent} onInspect={drawer.open} />}
      </TabPanel>}
      {tab === "decisions" && <TabPanel label="AI Decisions">
        <ErrorNote error={pipe.error} />
        {!pipe.data ? <Loading /> : <Decisions opps={pipe.data.opportunities} eventById={eventById} onInspect={drawer.open} />}
      </TabPanel>}
      {tab === "learning" && <TabPanel label="Learning">
        <ErrorNote error={learn.error} />
        {!learn.data ? <Loading /> : <Learning d={learn.data} />}
      </TabPanel>}
      <DecisionDrawer id={drawer.sel?.id || null} ticker={drawer.sel?.ticker} title={drawer.sel?.title} onClose={drawer.close} />
    </Shell>
  );
}

function News({ events, articles, oppByEvent, onInspect }: { events: any[]; articles: any[]; oppByEvent: Record<string, any>; onInspect: (id: string, t?: string, title?: string) => void }) {
  const [open, setOpen] = useState<string | null>(null);
  const sorted = [...events].sort((a, b) => (a.first_seen_at < b.first_seen_at ? 1 : -1));
  return (
    <Panel title="Financial events" hint="newest first · select one for its sources">
      {sorted.length === 0 ? <div className="empty">No financial events detected yet. The system checks the news continuously.</div> : (
        <div className="rows">
          {sorted.map((e) => {
            const opp = oppByEvent[e.event_id];
            const ver = verificationStatus(e.verification_state);
            const str = strength(opp?.score);
            const dec = decisionStatus(opp?.workflow_state);
            const isOpen = open === e.event_id;
            return (
              <div key={e.event_id}>
                <button className="row" aria-expanded={isOpen} onClick={() => setOpen(isOpen ? null : e.event_id)}>
                  <div>
                    <div className="row-title"><span className="ticker">{e.ticker}</span>{e.title}</div>
                    <div className="row-sub">{eventType(e.event_type)} · {when(e.first_seen_at)} · <Status tone={ver.tone}>{ver.label}</Status> · {e.independent_source_count} independent source{e.independent_source_count === 1 ? "" : "s"}</div>
                  </div>
                  <div className="row-end">
                    {opp ? <><span className="small">Strength <strong className="num">{opp.score ? Number(opp.score).toFixed(0) : "—"}</strong> · {str.label}</span><Status tone={dec.tone}>{dec.label}</Status></> : <span className="note">No opportunity</span>}
                  </div>
                </button>
                {isOpen && (
                  <div className="tabpanel" style={{ padding: "4px 4px 18px" }}>
                    {(e.rejection_reasons || []).length > 0 && <p className="small loss" style={{ marginBottom: 8 }}>{e.rejection_reasons.map(reason).join("; ")}</p>}
                    <ul className="feed">
                      {(e.evidence || []).map((x: any, i: number) => (
                        <li key={i}>
                          <Icon name={x.valid ? "ok" : "bad"} label={x.valid ? "valid source" : "invalid source"} />
                          <div><a href={x.url} target="_blank" rel="noopener noreferrer nofollow">{x.headline}</a><div className="note">{x.publisher} · {human(x.role)}</div></div>
                          <span className="when">{when(x.published_at)}</span>
                        </li>
                      ))}
                    </ul>
                    {opp && <button className="linkbtn" style={{ marginTop: 10 }} onClick={() => onInspect(opp.opportunity_id, e.ticker, e.title)}>See the full decision trail →</button>}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}
      <More summary={`All collected articles (${articles.length}) — including those rejected`}>
        <Table rows={articles} cols={[
          { h: "Found", r: (a: any) => when(a.discovered_at) },
          { h: "Headline", r: (a: any) => <a href={a.canonical_url} target="_blank" rel="noopener noreferrer nofollow">{a.headline}</a> },
          { h: "Stocks", r: (a: any) => (a.candidate_tickers || []).join(", ") },
          { h: "Text extracted", r: (a: any) => human(a.extraction_status) },
          { h: "Outcome", r: (a: any) => <StateTag value={a.verification_state} /> },
          { h: "Why", r: (a: any) => <span className="note">{(a.rejection_reasons || []).map(reason).join("; ")}</span> }]} />
        <p className="note">Rejected articles never become evidence. Syndicated copies of one story count as a single source.</p>
      </More>
    </Panel>
  );
}

function Decisions({ opps, eventById, onInspect }: { opps: any[]; eventById: Record<string, any>; onInspect: (id: string, t?: string, title?: string) => void }) {
  const sorted = [...opps].sort((a, b) => (a.updated_at < b.updated_at ? 1 : -1));
  return (
    <Panel title="What the AI decided" hint="select a decision for the complete analysis">
      {sorted.length === 0 ? <div className="empty">No decisions yet.</div> : (
        <div className="rows">
          {sorted.map((o) => {
            const dec = decisionStatus(o.workflow_state);
            const ev = eventById[o.event_id];
            const why = (o.rejection_codes || []).map(reason).join("; ");
            return (
              <button key={o.opportunity_id} className="row" onClick={() => onInspect(o.opportunity_id, o.ticker, ev?.title)}>
                <div>
                  <div className="row-title"><span className="ticker">{o.ticker}</span>{ev?.title || "Opportunity"}</div>
                  <div className="row-sub">{why || (o.score ? `Strength ${Number(o.score).toFixed(1)} of 100 · ${strength(o.score).label.toLowerCase()}` : "Did not reach scoring")} · {when(o.updated_at)}</div>
                </div>
                <div className="row-end"><Status tone={dec.tone}>{dec.label}</Status><Icon name="chevron" size={14} /></div>
              </button>
            );
          })}
        </div>
      )}
      <p className="note" style={{ marginTop: 14 }}>Five AI analysts propose; an independent critic reviews; deterministic rules have the final say. 85+ strength is required before risk checks.</p>
    </Panel>
  );
}

function Learning({ d }: { d: any }) {
  const names: Record<string, string> = Object.fromEntries((d.sources || []).map((s: any) => [s.source_id, s.publisher_name]));
  const evals = d.evaluations || [];
  const updates = d.source_updates || [];
  const movers = (d.sources || []).map((s: any) => ({ name: s.publisher_name, delta: Number(s.factual_reliability) - Number(s.initial_reliability), now: Number(s.factual_reliability) }));
  const biggest = [...movers].sort((a, b) => Math.abs(b.delta) - Math.abs(a.delta))[0];
  const cats: Record<string, number> = {};
  (d.cases || []).forEach((c: any) => { cats[c.error_category] = (cats[c.error_category] || 0) + 1; });
  const topCat = Object.entries(cats).sort((a, b) => b[1] - a[1])[0];
  const fills = d.execution_quality || [];
  const slip = fills.filter((x: any) => x.slippage_bps !== null).map((x: any) => Number(x.slippage_bps));
  const avgSlip = slip.length ? slip.reduce((a: number, b: number) => a + b, 0) / slip.length : null;
  const et = d.event_types || [];
  const loops = [
    { q: "Which news sources can be trusted", a: updates.length ? `${updates.length} reliability updates from ${evals.length} completed trade${evals.length === 1 ? "" : "s"}.${biggest ? ` Largest change: ${biggest.name} (${biggest.delta >= 0 ? "+" : ""}${biggest.delta.toFixed(2)} points).` : ""}` : "No updates yet — sources change only after completed trades." },
    { q: "Where past decisions went wrong", a: (d.cases || []).length ? `${d.cases.length} lesson${d.cases.length === 1 ? "" : "s"} recorded; most common: ${human(topCat?.[0])}.` : "No lessons yet." },
    { q: "Which kinds of news work", a: et.length ? et.map((r: any) => `${eventType(r.event_type)}: ${pct(r.average_return, 3)} average (${r.sample_count} trade${r.sample_count === 1 ? "" : "s"})`).join("; ") + "." : "No event statistics yet." },
    { q: "How well orders are executed", a: fills.length ? `${fills.length} fills; average price slippage ${avgSlip === null ? "not measurable" : `${avgSlip.toFixed(1)} basis points`}; ${fills.filter((x: any) => x.partial_fill).length} partial fill(s).` : "No fills yet." },
  ];
  return (
    <div className="stack">
      <Panel title="What the system is learning" hint={`from ${evals.length} completed trade${evals.length === 1 ? "" : "s"}`}>
        <ul className="checklist">
          {loops.map((l) => <li key={l.q}><Icon name="spark" /><div><div className="q">{l.q}</div><div className="a">{l.a}</div></div><span /></li>)}
        </ul>
        <p className="callout" style={{ marginTop: 12 }}>Learning is deliberately cautious: one trade can move a source by at most 2 points, risk rules are never changed by learning, and small samples are reported as small.</p>
      </Panel>
      <Panel title="Source reliability now" hint="factual reliability, 0–100">
        <BarList rows={[...movers].sort((a, b) => b.now - a.now).map((m) => ({ label: <span className="small">{m.name}</span>, value: m.now }))} max={100} format={(v) => v.toFixed(1)} />
        <More summary="Detailed statistics">
          <div><h3>Reliability over successive evaluations</h3><SourceReliabilityChart updates={updates} names={names} /></div>
          <div><h3>Average return by type of news</h3><EventPerformanceChart rows={et} /><p className="note">Averages are shrunk toward zero with a 5-trade prior, so a few results cannot dominate.</p></div>
          <div><h3>Source registry</h3>
            <Table rows={d.sources} cols={[
              { h: "Publisher", r: (s: any) => s.publisher_name }, { h: "Type", r: (s: any) => human(s.source_category) },
              { h: "Starting", r: (s: any) => Number(s.initial_reliability).toFixed(0), num: true },
              { h: "Factual", r: (s: any) => Number(s.factual_reliability).toFixed(2), num: true },
              { h: "Signal", r: (s: any) => Number(s.signal_usefulness).toFixed(2), num: true },
              { h: "Samples", r: (s: any) => Number(s.factual_sample_count).toFixed(2), num: true },
              { h: "Allowed", r: (s: any) => (s.allowlisted ? "yes" : "no") }]} /></div>
          <div><h3>Trade evaluations</h3>
            <Table rows={evals} empty="No evaluations yet." cols={[
              { h: "When", r: (e: any) => when(e.created_at) }, { h: "Assessment", r: (e: any) => human(e.error_category) },
              { h: "Direction", r: (e: any) => (e.directional_accuracy === null ? "n/a" : e.directional_accuracy ? "correct" : "wrong") },
              { h: "Return", r: (e: any) => pct(e.metrics?.realized_return, 3), num: true }, { h: "Learning", r: (e: any) => <StateTag value={e.learning_status} /> }]} /></div>
          <div><h3>Execution quality</h3>
            <Table rows={fills} empty="No fills yet." cols={[
              { h: "Stock", r: (x: any) => x.ticker }, { h: "Side", r: (x: any) => human(x.side) },
              { h: "Slippage", r: (x: any) => (x.slippage_bps === null ? "—" : `${Number(x.slippage_bps).toFixed(1)} bps`), num: true },
              { h: "Partial", r: (x: any) => (x.partial_fill ? "yes" : "no") }]} /></div>
          <div><h3>Decision lessons</h3>
            <Table rows={d.cases} empty="No lessons yet." cols={[
              { h: "Stock", r: (c: any) => c.ticker }, { h: "News type", r: (c: any) => eventType(c.event_type) },
              { h: "Expected", r: (c: any) => human(c.directional_hypothesis) }, { h: "Outcome", r: (c: any) => pct(c.outcome_return, 3), num: true },
              { h: "Assessment", r: (c: any) => human(c.error_category) }, { h: "Usable from", r: (c: any) => when(c.available_from) }]} />
            <p className="note">A lesson becomes available only after its outcome was known, so no decision ever uses information from the future.</p></div>
        </More>
      </Panel>
    </div>
  );
}
