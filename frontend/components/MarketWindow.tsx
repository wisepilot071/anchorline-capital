"use client";
import { useEffect, useState } from "react";
import { Company } from "./Company";

type Market = {
  as_of: string; opens?: string; closes?: string; exit_at?: string;
  review: {symbol:string; id:string; retry:boolean}[];
  approved: string[]; submitted: string[];
};
function stamp(date: number, timeZone: string) {
  return new Date(date).toLocaleString("en-US", { timeZone, month:"short", day:"numeric", hour:"numeric", minute:"2-digit" });
}
export function MarketWindow({market:m, inspect}: {market?:Market; inspect:(id:string,ticker:string)=>void}) {
  const [now, tick] = useState(0);
  useEffect(() => {
    tick(Date.now());
    const timer = setInterval(()=>tick(Date.now()),1000);
    return ()=>clearInterval(timer);
  },[]);
  if (!m || !now) return null;
  if (!m.opens || !m.closes) return <p>US session times unavailable.</p>;
  const open = Date.parse(m.opens), close = Date.parse(m.closes);
  const active = now >= open && now < close;
  const target = active ? close : open;
  const seconds = Math.ceil((target-now)/1000);
  const old = now-Date.parse(m.as_of)>300000 || seconds<=0 || (active && Date.parse(m.as_of)<open);
  const clock = [Math.floor(seconds/3600),Math.floor(seconds/60)%60,seconds%60].map(n=>String(n).padStart(2,"0")).join(":");
  return <section className="market-window" aria-label="US market and paper orders">
    <div>
      <strong>{seconds<=0 ? "Session ended" : <>US market {active?"closes":"opens"} in <time>{clock}</time></>}</strong>
      <div>{stamp(target,"Asia/Kolkata")} IST</div>
      <div>{stamp(target,"America/New_York")} ET</div>
      {seconds>0 && m.exit_at && <div>Exit orders · {stamp(Date.parse(m.exit_at),"Asia/Kolkata")} IST</div>}
      {seconds>0 && m.exit_at && <div>Flat account check · {stamp(close-300000,"Asia/Kolkata")} IST</div>}
    </div>
    <div>
      {old ? <strong>Waiting for updated order and watchlist data</strong> : <>
        <strong>{m.approved.length ? "Approved buys · "+m.approved.join(", ") : "No buys awaiting submission"}{m.submitted.length ? " · Active buys · "+m.submitted.join(", ") : " · No active buy orders"}</strong>
        {m.review.length ? <>
          <div>Opening review only · Select a company for the reason</div>
          {[false,true].map(retry=>{
            const items=m.review.filter(r=>r.retry===retry);
            return items.length ? <div className="review-chips" key={String(retry)}>
              {retry?"Retry quotes":"Reassess"}
              {items.map(r=><button key={r.id} onClick={()=>inspect(r.id,r.symbol)}><Company symbol={r.symbol}/></button>)}
            </div> : null;
          })}
        </> : <div>No companies awaiting opening review</div>}
      </>}
    </div>
  </section>;
}
