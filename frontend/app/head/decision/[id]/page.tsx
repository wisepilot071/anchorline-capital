"use client";
import Link from "next/link";
import { useParams } from "next/navigation";
import Shell from "@/components/Shell";
import { More, Panel, Table } from "@/components/ui";
import { DecisionTrail } from "@/components/DecisionDetail";
import { usePoll } from "@/lib/usePoll";
import { human, when } from "@/lib/format";

/** Full-page decision inspector (same content as the drawer, plus the raw audit records). */
export default function DecisionPage() {
  const { id } = useParams<{ id: string }>();
  const { data: d } = usePoll<any>(`/api/head/decision/${id}`, 60000);
  return (
    <Shell title={d ? `${d.opportunity.ticker} — decision trail` : "Decision trail"} sub={d?.event?.title || "From the original news to the final result and what was learned."} allow={["INVESTMENT_HEAD"]}>
      <p className="small" style={{ marginBottom: 12 }}><Link href="/head/intelligence?tab=decisions">← All AI decisions</Link></p>
      <Panel>
        <DecisionTrail id={id} />
        {d && <More summary={`Audit records for this decision (${(d.audit || []).length})`}>
          <Table rows={d.audit} empty="No audit records." cols={[
            { h: "#", r: (a: any) => a.audit_id, num: true }, { h: "When", r: (a: any) => when(a.timestamp) },
            { h: "Component", r: (a: any) => a.component }, { h: "Action", r: (a: any) => human(a.action) },
            { h: "State", r: (a: any) => (a.new_state ? human(a.new_state) : "—") },
            { h: "Result", r: (a: any) => (a.success ? "ok" : <span className="loss">failed · {a.reason_code}</span>) },
            { h: "Hash", r: (a: any) => <span className="mono">{String(a.hash || "").slice(0, 12)}…</span> }]} />
        </More>}
      </Panel>
    </Shell>
  );
}
