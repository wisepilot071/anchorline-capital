"use client";
import { useEffect, useState } from "react";
import Shell from "@/components/Shell";
import { ErrorNote, Loading, Panel, Status } from "@/components/ui";
import { usePoll } from "@/lib/usePoll";
import { human, when } from "@/lib/format";

const choices = {
  order: ["Start with", ["summary","Profit and cash"], ["trades","Company trades"]],
  tone: ["Writing style", ["warm","Conversational"], ["brief","Brief"]],
  zone: ["Trade times", ["ET","New York"], ["IST","India"]]
} as const;
type Prefs = {order:string; tone:string; zone:string};
type Report = {subject:string; report_id:string; generated_at:string; report_type:string; delivery_status:string};

export default function Mail(){
  const mail=usePoll<{reports:Report[]}>("/api/head/email",20000);
  const [code,setCode]=useState("");
  const [letter,setLetter]=useState<{subject:string;body:string}|null>(null);
  const [prefs,setPrefs]=useState<Prefs>({order:"summary",tone:"warm",zone:"ET"});
  const [note,setNote]=useState("");
  async function feedback(token:string,save=false){
    setNote(save?"Saving…":"Opening your report…");
    try {
      const res=await fetch("/api/feedback",{method:"POST",headers:{"Content-Type":"application/json"},
        body:JSON.stringify({code:token,prefs:save?prefs:undefined})});
      if(!res.ok) throw Error();
      const data=await res.json();
      if(!save){setLetter(data); if(data.prefs) setPrefs(data.prefs);}
      setNote(save?"Saved for the next closing report.":"");
    } catch {setNote(save?"Couldn’t save. Please try again.":"This private report is unavailable. If it just arrived, refresh in a minute.");}
  }
  useEffect(()=>{
    const key=location.hash.slice(8);
    if(location.hash.startsWith("#review=")&&/^[a-f0-9]{64}$/.test(key)){
      setCode(key); void feedback(key);
    }
  },[]);
  return <Shell title="Email" sub="Closing reports go out automatically after each US session through 20 December 2026." allow={["INVESTMENT_HEAD"]}>
    <ErrorNote error={mail.error}/>
    {letter && <Panel title={letter.subject} hint="Sent copy">
      <pre className="block" style={{whiteSpace:"pre-wrap",overflowWrap:"anywhere",maxHeight:"none"}}>{letter.body.split("\nPrivate report and optional feedback")[0]}</pre>
    </Panel>}
    <Panel title="What would help next time?" hint="Optional feedback">
      {letter ? <form onSubmit={e=>{e.preventDefault();void feedback(code,true)}} style={{display:"flex",gap:20,flexWrap:"wrap",alignItems:"end"}}>
        {(Object.keys(choices) as (keyof Prefs)[]).map(k=>{
          const [label,...options]=choices[k];
          return <label key={k} style={{display:"grid",gap:8}}>{label}
            <select style={{background:"#162136",color:"white",padding:10,borderRadius:8}} value={prefs[k]} onChange={e=>{setNote("");setPrefs({...prefs,[k]:e.target.value})}}>
              {options.map(([id,name])=><option key={id} value={id}>{name}</option>)}
            </select></label>;
        })}
        <button type="submit" className="btn" disabled={note==="Saving…"}>Save for next report</button>
      </form> : <p>Open the private link at the end of a closing email to read it here and choose the next report’s layout, writing style and time zone. No approval is needed for delivery.</p>}
      <p role="status">{note}</p>
    </Panel>
    <Panel title="Report history" hint="Sent means Gmail accepted the message">
      {!mail.data ? <Loading/> : !mail.data.reports.length ? <p>No reports yet.</p> :
        <div className="rows">{mail.data.reports.map(r=>
          <div className="row" key={r.report_id}>
            <div style={{minWidth:0,overflowWrap:"anywhere"}}><div className="row-title">{r.subject}</div>
              <div className="row-sub">{human(r.report_type)} · Created {when(r.generated_at)}</div>
              {r.delivery_status==="SENT" && <a style={{color:"#77b6ff"}} target="_blank" rel="noreferrer"
                href={"https://mail.google.com/mail/u/0/#search/"+encodeURIComponent('in:sent subject:"'+r.subject+'"')}>View in Gmail ↗</a>}
            </div>
            <div className="row-end"><Status tone={r.delivery_status==="SENT"?"ok":"warn"}>{human(r.delivery_status)}</Status></div>
          </div>)}</div>}
    </Panel>
  </Shell>
}
