"use client";
import {BUY_THRESHOLD} from "@/lib/plain";
import {useState} from "react";
import {useDesk} from "./OwnerDesk";
import {day,usd,when} from "@/lib/format";
import {Panel} from "./ui";

type Candidate={ticker:string;workflow_state:string;proposed_action?:string;score?:number;updated_at:string};
export function PaperBudget({system,enabled,market,opportunities,cash,orders,holdings}:{
  system?:any;enabled:boolean;
  market?:{score_threshold?:number;opens:string;closes:string;exit_at?:string;as_of:string};opportunities:Candidate[];cash:number;orders:any[];holdings:any[]
}){
  const [show,open]=useState(false);
  const [ticker,type]=useState("");
  const [amount,change]=useState("5000");
  const [confirm,review]=useState(false);
  const desk=useDesk();
  const d=desk.data;
  const symbols=Array.from(new Set(opportunities.map(o=>o.ticker)));
  const item=opportunities.find(o=>o.ticker===ticker);
  const buying=(t:string)=>orders.some(o=>o.ticker===t&&o.side==="buy"&&["RISK_APPROVED","SUBMITTING","ACCEPTED","SUBMITTED","PARTIALLY_FILLED"].includes(o.state));
  const held=(t:string)=>holdings.some(o=>o.ticker===t);
  const cutoff=Date.parse(market?.closes||"")-900000;
  const expired=!(cutoff>Date.now()) || Date.now()-Date.parse(market?.as_of||"")>300000 || market?.opens?.slice(0,10)!==d?.day;
  const v=Number(amount);
  const workers=system?.workers?.length??0;
  const providers=["primary_llm","secondary_llm","alpaca_paper_broker","alpaca_market_data","alpaca_news"];
  const healthy=providers.every(p=>system?.providers?.some((r:any)=>r.provider===p && r.status==="HEALTHY"));
  const status=!market||Date.now()-Date.parse(market.as_of)>300000?"Awaiting update":
    system?.safe_mode?.active||!enabled?"New buys paused":healthy&&workers>=4?"Agents online":"Checking services";
  const can=!!d?.online && !desk.busy && !expired;
  const threshold=market?.score_threshold??BUY_THRESHOLD;
  const active=opportunities.filter(o=>o.workflow_state==="OPPORTUNITY_SCORED" && Number(o.score)>=threshold && o.proposed_action==="OPEN_LONG_CANDIDATE");
  const watch=opportunities.filter(o=>o.workflow_state==="OPPORTUNITY_MONITORING" && o.proposed_action==="MONITOR");
  const valid=/^[A-Z][A-Z0-9.\-]{0,8}$/.test(ticker)&&Number.isInteger(v)&&v>=1000&&v<=Math.min(cash,10000)&&!held(ticker)&&!buying(ticker);
  function signal(t:string){
    if(held(t))return "Position open";
    if(buying(t))return "Buy pending";
    const o=opportunities.find(o=>o.ticker===t);
    if(!o)return "Watching for verified news";
    if(o.workflow_state==="OPPORTUNITY_SCORED")return "Awaiting risk checks";
    if(o.proposed_action==="SKIP")return "Skipped on current evidence";
    if(o.proposed_action==="MONITOR")return "Watching · no buy signal";
    return "No eligible buy";
  }
  return <Panel title="Paper investing" action={<button className="desk-main" aria-expanded={show} onClick={()=>open(!show)}>{show?"Close":"Allocate to a stock"}</button>}>
    <div className="desk-meta"><strong className={status==="Agents online"?"gain":""}>{status}</strong> · {workers} workers · {watch.length} watching · {active.length} buy signals awaiting risk review{active.length?" · "+active.map(o=>o.ticker).join(", "):""}</div>
    <p><strong>{threshold}/100</strong> minimum score for risk review · <a href="/head/intelligence?tab=breakouts">See 7-session breakouts →</a></p>
    <p className="muted">{usd(cash)} cash · Anyone can set a shared paper budget for a stock. An order requires an approved signal.</p>
    {show && <div className="budget-box">
      {!d?<p role="status">{desk.message||"Loading session…"}</p>:<>
        <div className="desk-between"><h3>{day(d.day)} · One US session · Shared paper account</h3></div>
        <form className="desk-form" onSubmit={e=>{
          e.preventDefault();if(!can||!valid)return;
          if(!confirm){review(true);return;}
          void desk.save({op:"budget",day:d.day,ticker,usd:v});review(false);
        }}>
          <label>Stock symbol<input list="desk-tickers" placeholder="e.g. JPM" value={ticker} maxLength={9} onChange={e=>{type(e.target.value.trim().toUpperCase());review(false);desk.tell("");}} required/></label>
          <datalist id="desk-tickers">{symbols.map(t=><option key={t} value={t}/>)}</datalist>
          <label>Maximum USD<input type="number" value={amount} min="1000" max="10000" step="1" onChange={e=>{change(e.target.value);review(false);desk.tell("");}} required/></label>
          <button className="desk-main" disabled={!can||!valid}>{confirm?"Confirm paper budget":"Review budget"}</button>
          {confirm&&<button type="button" onClick={()=>review(false)}>Cancel</button>}
        </form>
        {ticker&&<div className="desk-meta"><strong>{ticker}</strong> · {signal(ticker)}{item?.score!=null?" · Score "+Number(item.score).toFixed(1):""}</div>}
        {confirm && <div className="desk-confirm"><strong>Up to {usd(v,0)} in {ticker} for {day(d.day)}</strong>
          <p>If the AI approves a buy before {when(new Date(cutoff).toISOString())}, the agent can submit a limit order automatically. The loss and profit triggers are 10% from the fill. Fills and exit prices can differ.</p>
          <p>Scheduled exit starts {when(market?.exit_at)}. No real funds move.</p></div>}
        <p className="muted small">$1,000–$10,000 per entry. Whole shares must meet the $1,000 minimum. A budget caps each eligible buy for one session. Cash stays available until the agent places an order. Other stocks keep their usual rules.</p>
        <p role="status">{desk.message||(!can&&!desk.busy?"Waiting for the service or the next entry window.":"")}</p>
        {Object.entries(d.items).map(([symbol,value])=><div className="desk-between" key={symbol}>
          <span><strong>{symbol} · {usd(value,0)}</strong> · {signal(symbol)}</span>
          <button className="desk-subtle" disabled={!can||held(symbol)||buying(symbol)} onClick={()=>{
            if(window.confirm("Remove the budget for "+symbol+"? The AI will resume standard sizing. Existing orders are unchanged."))void desk.save({op:"budget",day:d.day,ticker:symbol,usd:0});
          }}>Remove cap</button></div>)}
      </>}
    </div>}
  </Panel>;
}
