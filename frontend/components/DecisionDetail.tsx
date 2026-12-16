"use client";
/** Level 3: the complete, immutable trail for one opportunity, from news to learning.
 * Used by the decision drawer (Intelligence, Portfolio) and the full-page inspector. */
import { outcome } from "@/lib/outcome";
import { Company } from "./Company";
import Link from "next/link";
import { ReactNode, useState } from "react";
import { Drawer, Icon, More, StateTag, Status, Table } from "./ui";
import { usePoll } from "@/lib/usePoll";
import { human, qty, signClass, usd, when, pct } from "@/lib/format";
import { BreakoutSummary } from "./Breakouts";
import { BUY_THRESHOLD, eventType, exitReason, reason, strength, verificationStatus } from "@/lib/plain";

const AGENT_NAMES: Record<string, string> = {
  RESEARCH_ANALYST: "Research analyst — what happened",
  FINANCIAL_ANALYST: "Financial analyst — why it matters",
  MARKET_ANALYST: "Market analyst — how the price may react",
  AI_RISK_ANALYST: "Risk analyst — what could go wrong",
  DECISION_AGENT: "Decision agent — the proposal",
};
const SKIP = new Set(["event_id", "ticker", "evidence_ids", "supporting_evidence_ids", "contradictory_evidence_ids", "rubric_inputs", "citations_urls", "supporting_evidence", "contradictory_evidence"]);

/** Renders an agent's structured output as readable fields — never raw JSON. */
function Fields({ output }: { output: Record<string, any> | null }) {
  if (!output) return <p className="muted">No valid output recorded.</p>;
  const entries = Object.entries(output).filter(([k, v]) => !SKIP.has(k) && v !== null && v !== "" && !(Array.isArray(v) && v.length === 0));
  return (
    <dl className="kv">
      {entries.map(([k, v]) => (
        <FieldRow key={k} k={k} v={v} />
      ))}
    </dl>
  );
}
function FieldRow({ k, v }: { k: string; v: any }) {
  let val: ReactNode;
  if (Array.isArray(v)) {
    const items = v.map((x) => (typeof x === "string" ? x : x?.statement || x?.name || x?.description || null)).filter(Boolean);
    if (!items.length) return null;
    val = <ul style={{ margin: 0, paddingLeft: 18 }}>{items.slice(0, 8).map((x, i) => <li key={i}>{x}</li>)}</ul>;
  } else if (typeof v === "object") return null;
  else val = /^[A-Z_]+$/.test(String(v)) ? human(String(v)) : String(v);
  return <><dt>{human(k)}</dt><dd>{val}</dd></>;
}

/** Check details are scalars or small objects (e.g. quote age); show them as readable text. */
function detailText(v: any): string {
  if (v === null || v === undefined) return "";
  if (typeof v !== "object") return String(v);
  if (Array.isArray(v)) return v.map(detailText).join(", ");
  return Object.entries(v).filter(([, x]) => x !== null && x !== undefined).map(([k, x]) => `${human(k).toLowerCase()} ${typeof x === "object" ? detailText(x) : x}`).join(" · ");
}

function Section({ n, title, children }: { n: number; title: string; children: ReactNode }) {
  return <section className="dsection"><h3><span className="step">{n}</span>{title}</h3>{children}</section>;
}

export function DecisionTrail({ id }: { id: string }) {
  const { data: d, error } = usePoll<any>(`/api/head/decision/${id}`, 30000);
  if (error && !d) return <div className="alert bad" role="alert">Could not load this decision ({error}).</div>;
  if (!d) return <div className="skeleton" style={{ marginTop: 16 }} />;
  const final = d.proposals?.find((v:any) => v.decision_id === d.opportunity.final_decision_id);
  const p = final?.payload || {};
  const score = d.scores?.find((v:any) => v.decision_id === final?.decision_id);
  const st = outcome({...d.opportunity, proposed_action:final?.proposed_action, decision_rationale:p.decision_rationale});
  const ver = verificationStatus(d.event?.verification_state);
  const trade = d.trades?.[0];
  const ev = d.evaluations?.[0];
  const sources: Record<string, string> = {};
  (d.evidence || []).forEach((e: any) => { sources[e.evidence_id] = e.headline; });
  return (
    <div>
      <section className="dsection">
        <div style={{ display: "flex", gap: 16, flexWrap: "wrap", alignItems: "center" }}>
          <Company symbol={d.opportunity.ticker} /><Status tone={st.tone}>{st.label}</Status>
          {score && <span className="muted">Strength <strong className="num" style={{ color: "var(--ink)" }}>{Number(score.weighted_score).toFixed(1)}</strong> / 100 · {strength(score.weighted_score).label}</span>}
          {trade && <span className={signClass(trade.realized_pnl)}>Result {usd(trade.realized_pnl)} ({pct(trade.realized_return)})</span>}
        </div>
        {d.breakout_7 && <BreakoutSummary row={d.breakout_7}/>}
        {!score && <p className="note" style={{marginTop:10}}>Only proposed buys that pass independent review and evidence checks receive a score.</p>}
        {(d.opportunity.rejection_codes || []).length > 0 && <p className="note" style={{ marginTop: 8 }}>Why it stopped: {d.opportunity.rejection_codes.map(reason).join("; ")}</p>}
      </section>

      <Section n={1} title="Original news">
        <p style={{ fontWeight: 600 }}>{d.event?.title}</p>
        <p className="note" style={{ margin: "4px 0 10px" }}>{eventType(d.event?.event_type)} · first seen {when(d.event?.first_seen_at)}</p>
        <ul className="feed">
          {(d.evidence || []).map((e: any) => (
            <li key={e.evidence_id}>
              <Icon name={e.valid ? "ok" : "bad"} label={e.valid ? "valid evidence" : "invalid evidence"} />
              <div><a href={e.url} target="_blank" rel="noopener noreferrer nofollow">{e.headline}</a><div className="note">{human(e.role)} source</div></div>
              <span className="when">{when(e.publication_time)}</span>
            </li>
          ))}
        </ul>
      </Section>

      <Section n={2} title="Why the system acted">
        <p>{p.decision_rationale || "No decision rationale was recorded (analysis did not reach a proposal)."}</p>
        {final && <dl className="kv" style={{ marginTop: 12 }}>
          <dt>Proposed action</dt><dd>{human(final.proposed_action)}{final.revision ? ` (revision ${final.revision})` : ""}</dd>
          {p.directional_hypothesis && <><dt>Expected direction</dt><dd>{human(p.directional_hypothesis)}</dd></>}
          {p.proposed_holding_period_sessions && <><dt>Planned holding</dt><dd>{p.proposed_holding_period_sessions} trading session(s)</dd></>}
          {p.uncertainty_level && <><dt>Uncertainty</dt><dd>{human(p.uncertainty_level)}</dd></>}
          {(p.thesis_invalidation_conditions || []).length > 0 && <><dt>Would exit early if</dt><dd>{p.thesis_invalidation_conditions.join("; ")}</dd></>}
        </dl>}
        {score && <More summary="How the strength score was calculated">
          <Table rows={Object.entries(score.criteria)} cols={[
            { h: "Criterion", r: (r: any) => human(r[0]) },
            { h: "Score", r: (r: any) => <span className={r[1].missing ? "loss" : ""}>{Number(r[1].score).toFixed(0)}</span>, num: true },
            { h: "Basis", r: (r: any) => <span className="note">{r[1].basis}</span> }]} />
          <p className="note">Rubric {score.rubric_version}. The current minimum for risk review is {d.score_threshold??BUY_THRESHOLD}/100. Lower scores from 55 are monitored. Below 55 or missing mandatory data stops the trade.</p>
        </More>}
      </Section>

      <Section n={3} title="AI analysis">
        {(d.agent_analyses || []).filter((a: any) => a.agent !== "CRITIC").length === 0 && <p className="muted">No AI analysis recorded.</p>}
        {(d.agent_analyses || []).filter((a: any) => a.agent !== "CRITIC").map((a: any) => (
          <More key={a.analysis_id} summary={<>{AGENT_NAMES[a.agent] || human(a.agent)} <span className="muted">· {a.valid ? "valid" : "invalid output"} · {a.provider}</span></>}>
            <Fields output={a.output} />
            {(a.validation_errors || []).length > 0 && <p className="loss small">Validation errors: {a.validation_errors.join("; ")}</p>}
            <p className="note">{a.model} · {a.latency_ms} ms · {a.input_tokens}/{a.output_tokens} tokens</p>
          </More>
        ))}
      </Section>

      <Section n={4} title="Independent critic">
        {(d.critic_reviews || []).length === 0 ? <p className="muted">No critic review recorded.</p> : d.critic_reviews.map((c: any) => (
          <div key={c.review_id} style={{ marginBottom: 10 }}>
            <Status tone={c.verdict === "PASS" ? "ok" : c.verdict === "REVISE" ? "warn" : "bad"}>{human(c.verdict)} · review {c.cycle}</Status>
            <span className="note"> · {c.independent_provider ? "independent provider" : "same provider as the analysts"}</span>
            {c.output?.review_summary && <p style={{ marginTop: 6 }}>{c.output.review_summary}</p>}
            {(c.output?.material_issues || []).length > 0 && <p className="small">Material issues: {c.output.material_issues.join("; ")}</p>}
            {(c.output?.missing_information || []).length > 0 && <p className="note">Missing information: {c.output.missing_information.join("; ")}</p>}
          </div>
        ))}
      </Section>

      <Section n={5} title="Evidence verification">
        <p><Status tone={ver.tone}>{ver.label}</Status> <span className="note">· {d.event?.independent_source_count ?? 0} independent source group(s){d.event?.has_primary_evidence ? " · includes a primary (official) source" : ""}</span></p>
        {(d.event?.contradictions || []).length > 0 && <p className="small" style={{ marginTop: 6 }}>Contradictions checked: {d.event.contradictions.map((c: any) => c.detail || c.label).join("; ")}</p>}
        {(d.event?.rejection_reasons || []).length > 0 && <p className="loss small" style={{ marginTop: 6 }}>{d.event.rejection_reasons.map(reason).join("; ")}</p>}
        {(d.event?.facts?.verified_facts || []).length > 0 && <More summary={`Verified facts (${d.event.facts.verified_facts.length})`}>
          <ul style={{ margin: 0, paddingLeft: 18 }}>{d.event.facts.verified_facts.map((f: any, i: number) => <li key={i}>{f.statement}</li>)}</ul>
        </More>}
      </Section>

      <Section n={6} title="Risk validation">
        {(d.risk_checks || []).length === 0 && <p className="muted">Did not reach risk validation.</p>}
        {(d.risk_checks || []).map((r: any) => {
          const failed = (r.check_results || []).filter((c: any) => !c.passed);
          return (
            <More key={r.risk_check_id} summary={<>{human(r.stage)} · {r.approved ? "approved" : "rejected"} · {when(r.validation_timestamp)}</>}>
              <p>{r.approved ? `Approved ${qty(r.approved_quantity)} shares (${usd(r.approved_notional)}); cash afterwards ${usd(r.projected_cash_after)}.` : `Rejected: ${(r.rejection_codes || []).map(reason).join("; ")}.`}
                {r.account_snapshot?.equity ? ` Exposure after: ${usd(r.exposure_after)} (${((Number(r.exposure_after) / Number(r.account_snapshot.equity)) * 100).toFixed(2)}% of equity).` : ""}</p>
              <ul className="checklist">
                {(r.check_results || []).map((c: any) => (
                  <li key={c.check}><Icon name={c.passed ? "ok" : "bad"} label={c.passed ? "passed" : "failed"} /><div>{human(c.check)}{c.code && <div className="note">{reason(c.code)}</div>}</div><span className="note">{detailText(c.detail)}</span></li>
                ))}
              </ul>
              {failed.length === 0 && <p className="note">All {r.check_results?.length || 0} deterministic checks passed.</p>}
            </More>
          );
        })}
      </Section>

      <Section n={7} title="Broker execution">
        <Table rows={d.order_intents} empty="No orders were placed." cols={[
          { h: "Order", r: (o: any) => <>{o.side === "BUY" ? "Buy" : "Sell"} · {human(o.purpose)}</> },
          { h: "Shares", r: (o: any) => qty(o.quantity), num: true }, { h: "Limit", r: (o: any) => usd(o.limit_price), num: true },
          { h: "Status", r: (o: any) => <StateTag value={o.state} /> }]} />
        {(d.fills || []).length > 0 && <More summary={`Fills and broker identifiers (${d.fills.length})`}>
          <Table rows={d.fills} cols={[
            { h: "Executed", r: (f: any) => when(f.executed_at, "ET") }, { h: "Side", r: (f: any) => human(f.side) },
            { h: "Shares", r: (f: any) => qty(f.qty), num: true }, { h: "Price", r: (f: any) => usd(f.price), num: true }]} />
          <Table rows={d.order_intents} cols={[{ h: "Client order id", r: (o: any) => <span className="mono">{o.client_order_id}</span> }, { h: "Attempts", r: (o: any) => o.submit_attempts, num: true }]} />
        </More>}
      </Section>

      <Section n={8} title="Actual outcome">
        {!trade ? <p className="muted">{(d.positions || []).some((x: any) => x.status !== "CLOSED") ? "Position still open." : "No completed trade."}</p> : (
          <dl className="kv">
            <dt>Bought → sold</dt><dd className="num">{usd(trade.avg_entry_price)} → {usd(trade.avg_exit_price)} · {qty(trade.quantity)} shares</dd>
            <dt>Result</dt><dd className={signClass(trade.realized_pnl)}>{usd(trade.realized_pnl)} ({pct(trade.realized_return)})</dd>
            <dt>Held</dt><dd>{trade.holding_sessions} trading session(s) · {when(trade.entry_at, "ET")} → {when(trade.exit_at, "ET")}</dd>
            <dt>Why it closed</dt><dd>{exitReason(trade.exit_reason)}</dd>
          </dl>
        )}
      </Section>

      <Section n={9} title="Learning feedback">
        {!ev ? <p className="muted">Not evaluated yet — learning happens only after a trade is fully closed.</p> : (
          <>
            <dl className="kv">
              <dt>Direction</dt><dd>{ev.directional_accuracy === null ? "Not measurable" : ev.directional_accuracy ? "Correct" : "Wrong"}</dd>
              <dt>Assessment</dt><dd>{human(ev.error_category)}</dd>
              <dt>Learning</dt><dd><StateTag value={ev.learning_status} /></dd>
            </dl>
            {ev.notes && <p className="note" style={{ marginTop: 8 }}>{ev.notes}</p>}
            {(ev.unavailable_metrics || []).length > 0 && <p className="note">Not measured (no data): {ev.unavailable_metrics.map(human).join(", ")}.</p>}
          </>
        )}
      </Section>

      <More summary={`Full lifecycle (${(d.transitions || []).length} recorded steps, ${(d.audit || []).length} audit entries)`}>
        <ul className="timeline">
          {(d.transitions || []).map((t: any) => (
            <li key={t.transition_id} className={/REJECT|FAIL/.test(t.to_state) ? "bad" : /FILLED|OPEN|APPLIED|UPDATED/.test(t.to_state) ? "good" : ""}>
              <strong>{human(t.to_state)}</strong> <span className="muted">· {t.entity_type.toLowerCase()} · {when(t.at)}</span>
              {t.reason && <div className="muted small">{t.reason}</div>}
            </li>
          ))}
        </ul>
      </More>
    </div>
  );
}

/** Drawer wrapper. `id` is an opportunity id; null keeps it closed. */
export function DecisionDrawer({ id, ticker, title, onClose }: { id: string | null; ticker?: string; title?: string; onClose: () => void }) {
  return (
    <Drawer open={!!id} onClose={onClose} title={ticker ? `${ticker} — decision trail` : "Decision trail"} sub={title}
      footer={id ? <Link href={`/head/decision/${id}`} className="small" style={{ whiteSpace: "nowrap" }}>Open full page <Icon name="external" size={12} /></Link> : null}>
      {id && <DecisionTrail id={id} />}
    </Drawer>
  );
}

export function useDrawer() {
  const [sel, setSel] = useState<{ id: string; ticker?: string; title?: string } | null>(null);
  return { sel, open: (id: string, ticker?: string, title?: string) => setSel({ id, ticker, title }), close: () => setSel(null) };
}
