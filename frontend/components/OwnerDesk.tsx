"use client";
import {useState,useEffect,useCallback} from "react";

export type Letter={id:string;body:string;subject:string;kind:string;sent:number};
export type Prefs={order:string;tone:string;zone:string;rank:string;note:string};
type Desk={online:boolean;day:string;letters:Letter[];items:Record<string,number>;prefs:Partial<Prefs>;receipt?:{ok:boolean;id:string;message:string}};
async function call(data:object){
  const r=await fetch("/api/desk",{method:"POST",cache:"no-store",headers:{"Content-Type":"application/json"},body:JSON.stringify(data)});
  const result=await r.json();
  if(!r.ok)throw new Error(result.message||"Please retry.");
  return result;
}
export function useDesk(letters=false){
  const [data,set]=useState<Desk|null>(null);
  const [loading,load]=useState(true);
  const [message,tell]=useState("");
  const [pending,wait]=useState({id:"",until:0});
  const refresh=useCallback(async()=>{
    try{
      const d=await call({op:"read",letters,pending:pending.id});
      set(d);
      if(pending.id&&d.receipt?.id===pending.id){
        wait({id:"",until:0}); tell(d.receipt.message);
      }else if(pending.id && Date.now()>pending.until){
        wait({id:"",until:0}); tell("No confirmation received. Check the saved settings before retrying.");
      }
    }catch{tell("The paper service is unavailable. Please retry.");set(null);}
    finally{load(false);}
  },[letters,pending]);
  useEffect(()=>{
    void refresh();
    const timer=setInterval(()=>void refresh(),pending.id?2500:30000);
    return ()=>clearInterval(timer);
  },[refresh,pending.id]);
  async function save(fields:object){
    tell("Sending to the paper service…");
    try{
      const result=await call(fields);
      if(!result.id){tell("Please try again.");return;}
      wait({id:result.id,until:Date.now()+125000});tell("Waiting for confirmation…");
    }catch(e){tell((e as Error).message);}
  }
  return {data,loading,refresh,save,message,busy:!!pending.id,tell};
}
