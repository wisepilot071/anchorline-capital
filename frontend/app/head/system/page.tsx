"use client";
import Shell from "@/components/Shell";
import { ErrorNote, Icon, Kpis, Loading, More, Panel, StateTag, Status, TabPanel, Table, Tabs, useTab } from "@/components/ui";
import { CostChart } from "@/components/charts";
import { usePoll } from "@/lib/usePoll";
import { human, usd, when } from "@/lib/format";
import { providerStatus } from "@/lib/plain";
import type { Tone } from "@/lib/plain";

const TABS = ["health", "costs", "audit"] as const;
type Tab = (typeof TABS)[number];

export default function SystemPage() {
  const [tab, setTab] = useTab<Tab>(TABS, "health");
  const sys = usePoll<any>(tab !== "costs" ? "/api/head/system" : null, 10000);
  const costs = usePoll<any>(tab === "costs" ? "/api/head/costs" : null, 60000);
  return (
    <Shell title="System" sub="Integrations, background workers, operating costs and the audit trail." allow={["INVESTMENT_HEAD"]}>
      <Tabs label="System sections" value={tab} onChange={setTab} tabs={[
        { id: "health", label: "Health & Integrations" }, { id: "costs", label: "Operating Costs" }, { id: "audit", label: "Audit & Activity" }]} />
      {tab === "health" && <TabPanel label="Health & Integrations"><ErrorNote error={sys.error} />{!sys.data ? <Loading /> : <Health d={sys.data} />}</TabPanel>}
      {tab === "costs" && <TabPanel label="Operating Costs"><ErrorNote error={costs.error} />{!costs.data ? <Loading /> : <Costs d={costs.data} />}</TabPanel>}
      {tab === "audit" && <TabPanel label="Audit & Activity"><ErrorNote error={sys.error} />{!sys.data ? <Loading /> : <Audit d={sys.data} />}</TabPanel>}
    </Shell>
  );
}

function Health({ d }: { d: any }) {
  const provs = (d.providers || []).map((p: any) => ({ p, st: providerStatus(p) }));
  const issues = provs.filter((x: any) => x.st.tone === "bad" || x.st.tone === "warn");
  const fine = provs.filter((x: any) => !(x.st.tone === "bad" || x.st.tone === "warn"));
  const counts: Record<string, number> = {};
  provs.forEach((x: any) => { counts[x.st.label] = (counts[x.st.label] || 0) + 1; });
  const openInc = (d.incidents || []).filter((i: any) => i.status === "OPEN");
  const workersOk = (d.workers || []).length > 0;
  const jobs = d.jobs || {};
  const ops: { tone: Tone; q: string; a: string }[] = [
    { tone: workersOk ? "ok" : "warn", q: "Background workers", a: workersOk ? `${d.workers.length} reporting · ${d.workers.map((w: any) => `${human(w.status).toLowerCase()}, last heartbeat ${when(w.last_heartbeat)}`).join("; ")}` : "No worker has reported yet." },
    { tone: jobs.DEAD ? "bad" : "ok", q: "Scheduled jobs", a: `${jobs.QUEUED || 0} waiting · ${jobs.RUNNING || 0} running · ${jobs.DEAD || 0} failed permanently` },
    { tone: d.safe_mode?.active ? "warn" : "ok", q: "Safe mode", a: d.safe_mode?.active ? `On — new purchases paused: ${Object.values(d.safe_mode.reasons || {}).map((r: any) => r.description).join("; ")}` : "Off — operating normally" },
    { tone: d.audit_chain.valid ? "ok" : "bad", q: "Audit trail", a: d.audit_chain.valid ? "Intact — no record has been altered" : `Broken at record #${d.audit_chain.broken_at}` },
  ];
  return (
    <div className="stack">
      {openInc.length > 0 && <div className="alerts">{openInc.map((i: any) => (
        <div key={i.incident_id || i.description} className={`alert ${/HIGH|CRITICAL/.test(i.severity) ? "bad" : ""}`}><Icon name={/HIGH|CRITICAL/.test(i.severity) ? "bad" : "warn"} />
          <div className="alert-body"><strong>{human(i.severity)} · {i.component}.</strong> {i.description} <span className="note">since {when(i.detected_at)}</span></div></div>
      ))}</div>}
      <Panel title="Integrations" hint={Object.entries(counts).map(([k, v]) => `${v} ${k.toLowerCase()}`).join(" · ")}>
        {issues.length > 0 && <div className="rows">
          {issues.map(({ p, st }: any) => (
            <div key={p.provider} className="row">
              <div><div className="row-title">{human(p.provider)}</div><div className="row-sub">{human(p.kind)}{p.last_error_class ? ` · last error: ${p.last_error_class}` : ""}{p.last_success_at ? ` · last success ${when(p.last_success_at)}` : ""}</div></div>
              <div className="row-end"><Status tone={st.tone}>{st.label}</Status></div>
            </div>
          ))}
        </div>}
        {issues.length === 0 && <p><Status tone="ok">No integration needs attention.</Status></p>}
        {fine.length > 0 && <More summary={`${fine.length} working normally`}>
          <div className="rows">
            {fine.map(({ p, st }: any) => (
              <div key={p.provider} className="row">
                <div><div className="row-title">{human(p.provider)}</div><div className="row-sub">{human(p.kind)}{p.last_success_at ? ` · last success ${when(p.last_success_at)}` : ""}{p.latency_ms ? ` · ${p.latency_ms} ms` : ""}</div></div>
                <div className="row-end"><Status tone={st.tone}>{st.label}</Status></div>
              </div>
            ))}
          </div>
        </More>}
        <More summary="Technical detail for every integration">
          <Table rows={d.providers} empty="No provider health recorded yet." cols={[
            { h: "Provider", r: (p: any) => p.provider }, { h: "Mode", r: (p: any) => human(p.mode) },
            { h: "Status", r: (p: any) => <StateTag value={p.status} /> }, { h: "Credentials", r: (p: any) => <StateTag value={p.auth_status} /> },
            { h: "Verified connection", r: (p: any) => (p.connection_verified ? "yes" : "no") }, { h: "Circuit", r: (p: any) => human(p.circuit_state) },
            { h: "Last error", r: (p: any) => <span className="mono">{p.last_error_class || ""}</span> }]} />
          <p className="note">“Awaiting credentials” means not configured yet; nothing is ever shown as connected without a genuine connection test.</p>
        </More>
      </Panel>
      <Panel title="Operations">
        <ul className="checklist">
          {ops.map((o) => <li key={o.q}><Icon name={o.tone} label={o.tone === "ok" ? "fine" : "attention"} /><div><div className="q">{o.q}</div><div className="a">{o.a}</div></div><span /></li>)}
        </ul>
      </Panel>
    </div>
  );
}

function Costs({ d }: { d: any }) {
  const today = d.daily?.[d.daily.length - 1];
  const requests = Object.values(today?.by_provider || {}).reduce((a: number, b: any) => a + b.requests, 0);
  const budget = Number(d.budget_usd);
  const spent = Number(today?.known_cost_usd || 0);
  return (
    <div className="stack">
      <Kpis items={[
        { label: "Known cost today", value: usd(spent, 2), sub: today?.total_is_complete ? "complete — no unknown items" : `${today?.unknown_cost_items} item(s) with unknown cost (never counted as zero)` },
        { label: "Daily AI budget", value: usd(budget, 2), sub: budget ? `${Math.min(100, (spent / budget) * 100).toFixed(0)}% used · AI pauses at the limit, exits continue` : "" },
        { label: "Requests today", value: String(requests), sub: today?.date ? `New York day ${today.date}` : "" },
      ]} />
      <Panel title="Daily cost" hint="brass bars = days that include items of unknown cost">
        <CostChart daily={d.daily} />
        <More summary="Breakdown by provider, infrastructure and individual requests">
          <div><h3>Today by provider</h3>
            <Table rows={Object.entries(today?.by_provider || {})} empty="No usage today." cols={[
              { h: "Provider", r: (r: any) => human(r[0]) }, { h: "Requests", r: (r: any) => r[1].requests, num: true },
              { h: "Known cost", r: (r: any) => usd(r[1].known_cost, 4), num: true }, { h: "Unknown-cost requests", r: (r: any) => r[1].unknown_requests, num: true },
              { h: "Pricing", r: (r: any) => (r[1].statuses || []).map(human).join(", ") }]} /></div>
          <div><h3>Infrastructure</h3>
            <Table rows={d.infrastructure} empty="No infrastructure costs recorded." cols={[
              { h: "Date", r: (c: any) => c.cost_date }, { h: "Category", r: (c: any) => human(c.category) }, { h: "Provider", r: (c: any) => c.provider },
              { h: "Amount", r: (c: any) => (c.amount === null ? <span className="loss">unknown</span> : usd(c.amount, 4)), num: true },
              { h: "Status", r: (c: any) => human(c.cost_status) }, { h: "Note", r: (c: any) => c.note }]} /></div>
          <div><h3>Recent requests (latest 100)</h3>
            <Table rows={(d.usage || []).slice(0, 100)} cols={[
              { h: "When", r: (u: any) => when(u.timestamp) }, { h: "Provider", r: (u: any) => human(u.provider) }, { h: "Purpose", r: (u: any) => human(u.request_type) },
              { h: "Tokens in / out", r: (u: any) => `${u.input_tokens} / ${u.output_tokens}`, num: true },
              { h: "Cost", r: (u: any) => (u.calculated_cost === null ? <span className="loss">unknown</span> : usd(u.calculated_cost, 5)), num: true },
              { h: "Pricing", r: (u: any) => human(u.cost_status) }]} /></div>
          {d.note && <p className="note">{d.note}</p>}
        </More>
      </Panel>
    </div>
  );
}

function Audit({ d }: { d: any }) {
  const feed = (d.recent_audit || []).slice(0, 20);
  return (
    <div className="stack">
      <Panel title="Audit trail" action={<Status tone={d.audit_chain.valid ? "ok" : "bad"}>{d.audit_chain.valid ? "Intact — every record links to the one before" : `Broken at record #${d.audit_chain.broken_at}`}</Status>}>
        <ul className="feed">
          {feed.map((a: any) => (
            <li key={a.audit_id}>
              <Icon name={a.success ? "ok" : "bad"} label={a.success ? "succeeded" : "failed"} />
              <div>{human(a.action)} <span className="note">· {human(a.component)}{a.reason_code ? ` · ${human(a.reason_code)}` : ""}</span></div>
              <span className="when">{when(a.timestamp)}</span>
            </li>
          ))}
        </ul>
        <More summary={`Full records (latest ${(d.recent_audit || []).length})`}>
          <Table rows={d.recent_audit} cols={[
            { h: "#", r: (a: any) => a.audit_id, num: true }, { h: "When", r: (a: any) => when(a.timestamp) }, { h: "Component", r: (a: any) => a.component },
            { h: "Action", r: (a: any) => human(a.action) }, { h: "Record", r: (a: any) => <span className="mono">{a.entity_type}:{String(a.entity_id).slice(0, 18)}</span> },
            { h: "State", r: (a: any) => (a.new_state ? human(a.new_state) : "—") },
            { h: "Result", r: (a: any) => (a.success ? "ok" : <span className="loss">failed · {a.reason_code}</span>) },
            { h: "Hash", r: (a: any) => <span className="mono">{String(a.hash).slice(0, 10)}…</span> }]} />
        </More>
      </Panel>
      <Panel title="Background jobs and incidents">
        <More summary={`Recent jobs (${(d.recent_jobs || []).length})`}>
          <Table rows={d.recent_jobs} empty="No jobs." cols={[
            { h: "Job", r: (j: any) => human(j.job_type) }, { h: "Queue", r: (j: any) => j.queue }, { h: "Status", r: (j: any) => <StateTag value={j.status} /> },
            { h: "Attempts", r: (j: any) => `${j.attempts}/${j.max_attempts}`, num: true }, { h: "Updated", r: (j: any) => when(j.updated_at) },
            { h: "Last error", r: (j: any) => <span className="note">{j.last_error || ""}</span> }]} />
        </More>
        <More summary={`Incident history (${(d.incidents || []).length})`}>
          <Table rows={d.incidents} empty="No incidents recorded." cols={[
            { h: "Detected", r: (i: any) => when(i.detected_at) }, { h: "Severity", r: (i: any) => <StateTag value={i.severity} /> },
            { h: "Component", r: (i: any) => i.component }, { h: "What happened", r: (i: any) => i.description },
            { h: "Status", r: (i: any) => <StateTag value={i.status} /> }]} />
        </More>
      </Panel>
    </div>
  );
}
