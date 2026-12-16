"use client";
import {useEffect, useState} from "react";
import {Company} from "./Company";
import {Panel, Status} from "./ui";
import {usd, when} from "@/lib/format";
import {BUY_THRESHOLD} from "@/lib/plain";

const labels = {
  PRIOR_CLOSE:"Prior close", WAITING:"Awaiting fresh data", INCOMPLETE:"Missing sessions",
  ABOVE:"Above · unconfirmed", CONFIRMED:"Confirmed", NEAR:"Within 1%", BELOW:"Below high"
};
type Row = {
  ticker:string; available:boolean; status:keyof typeof labels; high:number; low:number;
  closes:number[]; change_pct:number; volume_ratio?:number; price?:number; gap_pct?:number;
  last_bar?:string; minute_feed?:string; daily_feed?:string;
};
type Market = {previous_sessions?:string[]; opens:string; closes:string; breakouts?:Row[]; scan_error?:boolean; score_threshold?:number};
const percent = (n:number) => (n>0?"+":"")+n.toFixed(2)+"%";
function Trend({row:r}:{row:Row}){
  const min=Math.min(...r.closes), span=Math.max(...r.closes)-min;
  return <svg width="92" height="32" viewBox="0 0 92 32" role="img" aria-label={"Seven closes in dollars, "+r.closes.join(", ")}>
    <polyline fill="none" stroke="currentColor" strokeWidth="2" strokeLinejoin="round"
      points={r.closes.map((v,i)=>(i*14+4)+","+(span?28-24*(v-min)/span:16)).join(" ")}/>
  </svg>;
}
export function BreakoutSummary({row:r}:{row:Row}){
  return <p className="note">At review · {labels[r.status]}{r.available && <> · 7-session high {usd(r.high)} · Change {percent(r.change_pct)}</>}
    {r.volume_ratio!=null && <> · Volume {r.volume_ratio.toFixed(2)}×</>}</p>;
}
export function Breakouts({market:m}:{market:Market}){
  const [q,search]=useState("");
  const [now,tick]=useState(Date.now());
  useEffect(()=>{const id=setInterval(()=>tick(Date.now()),10000);return ()=>clearInterval(id);},[]);
  const dates=m.previous_sessions||[];
  const live=now>=Date.parse(m.opens)&&now<Date.parse(m.closes);
  const rows=(m.breakouts||[]).filter(r=>r.ticker.includes(q.trim().toUpperCase()))
    .map(r=>r.available && ((r.last_bar && (!live || now-Date.parse(r.last_bar)>180000)) || (live && !r.last_bar))
      ? {...r,status:"WAITING" as const, price:undefined, gap_pct:undefined,volume_ratio:undefined,last_bar:undefined}:r)
    .sort((a,b)=>(Number(b.status==="CONFIRMED")-Number(a.status==="CONFIRMED"))||((b.gap_pct??-Infinity)-(a.gap_pct??-Infinity)));
  return <Panel title="7-session breakout watch" hint={dates.length===7?dates[0]+" to "+dates[6]+" · US trading dates":undefined}>
    <div className="break-header">
      <div><strong>{live?"Completed one-minute bars":"Market closed · prior closes only"}</strong>
        <p className="muted">Watching up to 40 recent candidates. A buy requires verified news, a score of at least {m.score_threshold??BUY_THRESHOLD}/100 and risk approval.</p>
      </div>
      <input type="search" aria-label="Filter breakout watch by ticker" placeholder="Find a ticker" value={q} onChange={e=>search(e.target.value)}/>
    </div>
    <p className="note">Confirmation requires two consecutive minute closes above the seven-session high. Their average volume must reach 1.5× the preceding five minutes on the same feed. A breakout alone never triggers a buy.</p>
    {rows.map(r=><div key={r.ticker} className="break-row">
      <Company symbol={r.ticker}/>
      {r.available && <>
        <div style={{color:r.change_pct<0?"var(--loss)":"var(--accent)"}}><Trend row={r}/><b>{percent(r.change_pct)}</b><small>7-session change</small></div>
        <div><small>Low – high · {r.daily_feed?.toUpperCase()}</small><strong>{usd(r.low)} – {usd(r.high)}</strong></div>
        <div><small>{r.status==="PRIOR_CLOSE"?"Prior close":"Minute close"} · vs high</small>
          <strong>{r.price!=null && r.gap_pct!=null?usd(r.price)+" · "+percent(r.gap_pct):"—"}</strong></div>
      </>}
      <div><Status tone={r.status==="CONFIRMED"?"ok":r.status==="ABOVE"||r.status==="NEAR"?"warn":"neutral"}>{labels[r.status]}</Status>
        {r.last_bar&&<small>{r.minute_feed?.toUpperCase()} · {when(r.last_bar)}{r.volume_ratio!=null?" · "+r.volume_ratio.toFixed(2)+"× volume":""}</small>}</div>
    </div>)}
    {!rows.length && <p role="status">{m.scan_error?"Market data unavailable. Retrying on the next update.":q?"No matching ticker in this watchlist.":"No candidates to display yet."}</p>}
  </Panel>;
}
