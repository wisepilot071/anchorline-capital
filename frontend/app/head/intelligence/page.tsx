"use client";
import { MarketWindow } from "@/components/MarketWindow";
import { useState } from "react";
import { Mark } from "@/components/Company";
import { hasScore, outcome } from "@/lib/outcome";
import Shell from "@/components/Shell";
import { BarList, ErrorNote, Icon, Loading, More, Panel, StateTag, Status, TabPanel, Table, Tabs, useTab } from "@/components/ui";
import { EventPerformanceChart, SourceReliabilityChart } from "@/components/charts";
import { DecisionDrawer, useDrawer } from "@/components/DecisionDetail";
import { usePoll } from "@/lib/usePoll";
import { human, pct, when } from "@/lib/format";
import { Breakouts } from "@/components/Breakouts";
import { BUY_THRESHOLD, eventType, reason, verificationStatus } from "@/lib/plain";

const TABS = ["news", "decisions", "breakouts", "learning"] as const;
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
      <MarketWindow market={pipe.data?.market} inspect={drawer.open} />
      <Tabs label="Intelligence sections" value={tab} onChange={setTab} tabs={[
        { id: "news", label: "News & Opportunities" }, { id: "decisions", label: "AI Decisions" }, { id: "breakouts", label: "Breakouts" }, { id: "learning", label: "Learning" }]} />
      {tab === "news" && <TabPanel label="News & Opportunities">
        <ErrorNote error={intel.error || pipe.error} />
        {!intel.data || (!pipe.data && !pipe.error) ? <Loading /> : <News events={intel.data.events} articles={intel.data.articles} oppByEvent={oppByEvent} onInspect={drawer.open} />}
      </TabPanel>}
      {tab === "decisions" && <TabPanel label="AI Decisions">
        <ErrorNote error={pipe.error} />
        {!pipe.data ? <Loading /> : <Decisions opps={pipe.data.opportunities} eventById={eventById} onInspect={drawer.open} />}
      </TabPanel>}
      {tab === "breakouts" && <TabPanel label="Breakouts">
        <ErrorNote error={pipe.error} />
        {pipe.data ? <Breakouts market={pipe.data.market}/> : !pipe.error && <Loading/>}
      </TabPanel>}
      {tab === "learning" && <TabPanel label="Learning">
        <ErrorNote error={learn.error} />
        {!learn.data ? <Loading /> : <Learning d={learn.data} />}
      </TabPanel>}
      <DecisionDrawer id={drawer.sel?.id || null} ticker={drawer.sel?.ticker} title={drawer.sel?.title} onClose={drawer.close} />
    </Shell>
  );
}

function ReviewTools({items, filters, filter, choose, query, search}:any) {
  return <>
    <div className="review-tools">
      <div className="review-filters" role="group" aria-label="Filter results">
        {Object.entries(filters).map(([name, test])=>
          <button key={name} aria-pressed={filter===name} onClick={()=>choose(name)}>
            {name}<span>{items.filter(test as (x:any)=>boolean).length}</span>
          </button>)}
      </div>
      <input type="search" aria-label="Search ticker or headline" placeholder="Search ticker or headline" value={query} onChange={e=>search(e.target.value)} />
    </div>
    <details className="score-guide"><summary>How does scoring work?</summary>
      <p>Verified news can still lead to a skip. Only a proposed buy that passes independent review and evidence checks gets a score out of 100. Scores of {BUY_THRESHOLD} or higher qualify for risk checks. Missing required data blocks a trade.</p>
    </details>
  </>;
}

function ReviewRow({e,o,expanded,select}: {e?:any;o?:any;expanded?:boolean;select:()=>void}) {
  const result = outcome(o,e);
  const ticker=e?.ticker || o.ticker;
  const verification=e && verificationStatus(e.verification_state);
  const count=e?.independent_source_count;
  return <button className="review-row" aria-expanded={expanded} onClick={select}>
    <span className="review-company"><Mark symbol={ticker}/><b>{ticker}</b></span>
    <span className="review-story">
      <strong>{e?.title || "Opportunity review"}</strong>
      <span className="review-meta">
        {e && e.event_type!=="OTHER" && <span>{eventType(e.event_type)}</span>}
        <span>{when(expanded===undefined ? o.updated_at : e.first_seen_at)}</span>
        {e && <span>{count} independent source{count===1?"":"s"}</span>}
        {e && o && <span className={"review-"+verification.tone}>{verification.label}</span>}
      </span>
      <span className="review-why">{result.why}</span>
    </span>
    <span className="review-result">
      {hasScore(o) && <span className="review-score">{Number(o.score).toFixed(1)} <small>/ 100</small></span>}
      <span className={"review-tag review-"+result.tone}>{result.label}</span>
    </span>
    <span className="review-arrow"><Icon name="chevron" size={15}/></span>
  </button>;
}

function matches(query:string,e:any,o?:any) {
  return [e?.ticker,o?.ticker,e?.title,o?.decision_rationale].join(" ").toLowerCase().includes(query.trim().toLowerCase());
}

function News({ events, articles, oppByEvent, onInspect }: { events: any[]; articles: any[]; oppByEvent: Record<string, any>; onInspect: (id: string, t?: string, title?: string) => void }) {
  const [open, setOpen] = useState<string | null>(null);
  const sorted = [...events].sort((a, b) => (a.first_seen_at < b.first_seen_at ? 1 : -1));
  const [filter,choose]=useState("All");
  const [query,search]=useState("");
  const filters:Record<string,(e:any)=>boolean> = {
    All:()=>true, Verified:e=>e.verification_state==="VERIFIED",
    Scored:e=>hasScore(oppByEvent[e.event_id]),
    "Not verified":e=>e.verification_state!=="VERIFIED",
  };
  const visible=sorted.filter(filters[filter]).filter(e=>matches(query,e,oppByEvent[e.event_id]));
  return (
    <Panel title="Financial events" hint="Select a story to see its sources">
      <ReviewTools {...{items:sorted,filters,filter,choose,query,search}}/>
      {visible.length===0 ? <div className="empty">{sorted.length?"No stories match these filters.":"No events yet."}</div> : (
        <div className="review-list">
          {visible.map(e=>{
            const opp=oppByEvent[e.event_id];
            const isOpen=open===e.event_id;
            return <div key={e.event_id}>
              <ReviewRow e={e} o={opp} expanded={isOpen} select={()=>setOpen(isOpen?null:e.event_id)}/>
              {isOpen && <div className="review-details">
                <p>{outcome(opp,e).why}</p>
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
                }
              </div>;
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
  const [filter,choose]=useState("All");
  const [query,search]=useState("");
  const filters:Record<string,(o:any)=>boolean>={
    All:()=>true, Scored:hasScore, "AI skipped":o=>o.proposed_action==="SKIP",
    "Data issues":o=>["ANALYSIS_INCOMPLETE","ENRICHMENT_FAILED"].includes(o.workflow_state),
  };
  const visible=sorted.filter(filters[filter]).filter(o=>matches(query,eventById[o.event_id],o));
  return (
    <Panel title="AI decisions" hint="Select a company for the full decision trail">
      <ReviewTools {...{items:sorted,filters,filter,choose,query,search}}/>
      <div className="review-list">{visible.map(o=>
        <ReviewRow key={o.opportunity_id} o={o} e={eventById[o.event_id]} select={()=>onInspect(o.opportunity_id,o.ticker,eventById[o.event_id]?.title)}/>
      )}</div>
      {!visible.length && <p className="empty">{sorted.length?"No decisions match these filters.":"No decisions yet."}</p>}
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
