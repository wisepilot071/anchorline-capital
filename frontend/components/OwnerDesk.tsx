"use client";
import {useState,useEffect,useCallback} from "react";

export type Letter={id:string;body:string;subject:string;kind:string;sent:number};
export type Prefs={order:string;tone:string;zone:string;rank:string;note:string};
type Desk={owner:boolean;online:boolean;day:string;letters:Letter[];items:Record<string,number>;prefs:Partial<Prefs>;receipt?:{ok:boolean;id:string;message:string}};
async function call(data:object){
  const r=await fetch("/api/desk",{method:"POST",cache:"no-store",headers:{"Content-Type":"application/json"},body:JSON.stringify(data)});
  const result=await r.json();
  if(!r.ok && !result.locked)throw new Error(result.message||"Please retry.");
  return result;
}
export function useDesk(review=""){
  const [data,set]=useState<Desk|null>(null);
  const [loading,load]=useState(true);
  const [message,tell]=useState("");
  const [pending,wait]=useState({id:"",until:0});
  const refresh=useCallback(async()=>{
    try{
      const d=await call({op:"read",review,pending:pending.id});
      set(d.locked?null:d);
      if(pending.id&&d.receipt?.id===pending.id){
        wait({id:"",until:0}); tell(d.receipt.message);
      }else if(pending.id && Date.now()>pending.until){
        wait({id:"",until:0}); tell("No confirmation received. Check the saved settings before retrying.");
      }
    }catch{tell("The private service is unavailable. Please retry.");set(null);}
    finally{load(false);}
  },[review,pending]);
  useEffect(()=>{
    void refresh();
    const timer=setInterval(()=>void refresh(),pending.id?2500:30000);
    return ()=>clearInterval(timer);
  },[refresh,pending.id]);
  async function save(fields:object){
    tell("Sending to the paper service…");
    try{
      const result=await call({...fields,review});
      if(!result.id){set(null);tell("Please sign in again.");return;}
      wait({id:result.id,until:Date.now()+125000});tell("Waiting for confirmation…");
    }catch(e){tell((e as Error).message);}
  }
  return {data,loading,refresh,save,message,busy:!!pending.id,tell};
}
export function OwnerLogin({refresh}:{refresh:()=>void}){
  const [sent,mark]=useState(false);
  const [busy,setBusy]=useState(false);
  const [msg,tell]=useState("");
  return <div className="desk-login">
    <h3>Private access</h3>
    <p className="muted">Sign in once to read sent reports, give feedback and set paper budgets. Reports still send automatically.</p>
    <form className="desk-form" onSubmit={async e=>{
      e.preventDefault();setBusy(true);
      const value=new FormData(e.currentTarget).get("value");
      try{
        if(sent){
          await call({op:"verify",code:value});refresh();
        }else{
          await call({op:"login",email:value});mark(true);
          tell("If the address matches the owner account, a code will arrive within a minute. It expires in 10 minutes.");
        }
      }catch(err){tell((err as Error).message);}finally{setBusy(false);}
    }}>
      <label>{sent?"One-time code":"Owner email"}
        <input key={sent?"code":"address"} name="value" type={sent?"text":"email"} required autoComplete={sent?"one-time-code":"email"} maxLength={sent?10:254} placeholder={sent?"10 characters":"Your account email"} /></label>
      <button disabled={busy} className="desk-main">{sent?"Sign in":"Email me a code"}</button>
      {sent&&<button type="button" onClick={()=>{mark(false);tell("");}}>Start over</button>}
    </form>
    <p role="status">{msg}</p>
  </div>;
}
export function SignOut(){
  return <button className="desk-subtle" onClick={async()=>{await call({op:"logout"});location.href=location.pathname;}}>Sign out</button>;
}
