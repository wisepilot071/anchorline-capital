"use client";
import { useEffect, useState } from "react";
import Shell from "@/components/Shell";
import { ErrorNote, Loading, Panel, Status } from "@/components/ui";
import {useDesk, type Prefs} from "@/components/OwnerDesk";
import { usePoll } from "@/lib/usePoll";
import { human, when } from "@/lib/format";

const choices = {
  order: ["Lead with", ["summary","Results and cash"], ["trades","Company trades"]],
  tone: ["Writing style", ["warm","Conversational"], ["brief","Concise"]],
  rank: ["Closing trade order", ["time","First trade first"], ["impact","Largest gain or loss first"]],
  zone: ["Greeting and closing trade times", ["ET","New York (ET)"], ["IST","India (IST)"]]
} as const;
const defaults:Prefs={order:"summary",tone:"warm",zone:"ET",rank:"time",note:""};
type Report = {subject:string; report_id:string; generated_at:string; report_type:string; delivery_status:string};

function Feedback({desk}:{desk:ReturnType<typeof useDesk>}){
  const [draft,change]=useState<Prefs|null>(null);
  const prefs=draft??{...defaults,...desk.data?.prefs,note:""};
  const [hint,explain]=useState("");
  function suggest(note:string){
    const patch:Partial<Prefs>={};
    if(/brief|shorter|concise|less text/i.test(note))patch.tone="brief";
    else if(/friendl|warm|conversational/i.test(note))patch.tone="warm";
    if(/\bIST\b|india/i.test(note))patch.zone="IST";
    else if(/\bET\b|new york/i.test(note))patch.zone="ET";
    if(/trades? first|companies first/i.test(note))patch.order="trades";
    else if(/summary first|cash first|results first|gains? and loss(?:es)?|portfolio first/i.test(note))patch.order="summary";
    if(/largest|biggest|impact/i.test(note))patch.rank="impact";
    else if(/chronological|time order/i.test(note))patch.rank="time";
    explain(Object.keys(patch).length?"Review the selected choices above. Other requests will be saved as notes.":"");
    change({...prefs,...patch,note});desk.tell("");
  }
  return <aside className="feedback-side">
    <Panel title="For the next email">
      <form className="desk-form stacked" onSubmit={e=>{e.preventDefault();void desk.save({op:"format",prefs},()=>{
          change(null);
          explain("");
          desk.tell("Saved. Your selections apply to future reports. You can write another note now.");
        });}}>
        <p className="muted">These choices are shared. Emails already sent stay unchanged.</p>
        {(Object.keys(choices) as (keyof typeof choices)[]).map(k=>{
          const [label,...options]=choices[k];
          return <label key={k}>{label}
            <select disabled={desk.busy} value={prefs[k]} onChange={e=>{change({...prefs,[k]:e.target.value});desk.tell("");}}>
              {options.map(([id,name])=><option key={id} value={id}>{name}</option>)}
            </select></label>;
        })}
        <div className="small muted">Reports open with a time-based greeting. The summary includes gains, losses, portfolio value and cash. News links are omitted. The email ends with “Thank you, Anchorline Capital.”</div>
        <label>What should change?
          <textarea disabled={desk.busy} rows={4} maxLength={500} value={prefs.note} placeholder="Shorter, results first, largest moves first, times in IST…" onChange={e=>suggest(e.target.value)}/>
        </label>
        <p className="small muted">{hint||"Only the choices above change automatically. Other requests are saved as notes. Leave out personal details."}</p>
        <button className="desk-main" disabled={desk.busy||!desk.data?.online}>Save feedback</button>
        <p role="status">{desk.message||(!desk.data?.online?"Waiting for the paper service.":"")}</p>
      </form>
    </Panel>
  </aside>;
}
export default function Mail(){
  const mail=usePoll<{reports:Report[]}>("/api/head/email",30000);
  const [id,select]=useState("");
  useEffect(()=>{if(location.hash.startsWith("#review="))history.replaceState(null,"",location.pathname);},[]);
  const desk=useDesk(true);
  const {data}=desk;
  const copies=data?.letters||[];
  const selected=copies.find(r=>r.id===id)||copies[0];
  return <Shell title="Sent emails" sub="Public paper reports and feedback. Email addresses and private links are hidden." allow={["INVESTMENT_HEAD"]}>
    <div className="stack">
      <ErrorNote error={mail.error}/>
      {desk.loading?<Loading/>:!data?<Panel title="Read your reports"><p role="status">{desk.message}</p></Panel>:
        <div className="desk-layout">
          <div className="stack">
            {selected?<Panel title={selected.subject}>
              <div className="desk-meta"><Status tone="ok">Gmail Sent</Status> · {human(selected.kind)} · {when(new Date(selected.sent).toISOString())}</div>
              {copies.length>1&&<label className="desk-pick">Read another email
                <select value={selected.id} onChange={e=>select(e.target.value)}>{copies.map(r=><option value={r.id} key={r.id}>{r.subject}</option>)}</select>
              </label>}
              <article className="desk-letter">{selected.body.split(/(https:\/\/[^\s]+)/g).map((t,i)=>t.startsWith("https://")?<a key={i} href={t} target="_blank" rel="noreferrer">{t}</a>:t)}</article>
            </Panel>:<Panel title="Sent copies"><p>Waiting for Gmail verification.</p></Panel>}
          </div>
          <Feedback desk={desk}/>
        </div>}
      <Panel title="Report history" hint="Gmail Sent confirms sending, not inbox delivery">
        {!mail.data?<Loading/>:<div className="rows">{mail.data.reports.map(r=>{
          const copy=copies.find(c=>c.id===r.report_id);
          const inner=<><div style={{minWidth:0}}><div className="row-title">{r.subject}</div>
          <div className="row-sub">{human(r.report_type)} · {copy?"Sent "+when(new Date(copy.sent).toISOString()):"Created "+when(r.generated_at)}</div></div>
          <div className="row-end"><Status tone={r.delivery_status==="SENT"?"ok":"warn"}>{human(r.delivery_status)}</Status></div></>;
          return copy?<button className="row" key={r.report_id} onClick={()=>{select(copy.id);window.scrollTo({top:0,behavior:"smooth"});}}>{inner}</button>:
            <div className="row" key={r.report_id}>{inner}</div>;
        })}</div>}
      </Panel>
    </div>
  </Shell>;
}
