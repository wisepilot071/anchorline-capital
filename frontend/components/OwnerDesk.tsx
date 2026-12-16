"use client";
import {useState,useEffect,useCallback,useRef} from "react";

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
  const [sending,send]=useState(false);
  const afterSave=useRef<(()=>void)|undefined>(undefined);
  const request=useRef(0);
  const refresh=useCallback(async()=>{
    const seq=++request.current;
    try{
      const d:Desk=await call({op:"read",letters,pending:pending.id});
      if(seq!==request.current)return;
      set(d);
      if(pending.id && d.receipt?.id===pending.id){
        const done=afterSave.current;
        afterSave.current=undefined;
        wait({id:"",until:0});
        tell(d.receipt.message);
        if(d.receipt.ok===true)done?.();
      }else if(pending.id && Date.now()>pending.until){
        afterSave.current=undefined;
        wait({id:"",until:0});tell("No confirmation received. Check the saved settings before retrying.");
      }
    }catch{
      if(seq!==request.current)return;
      // Keep the form mounted during a service outage so unsaved text survives.
      set(previous=>previous?{...previous,online:false}:null);
      if(pending.id && Date.now()>pending.until){
        afterSave.current=undefined;
        wait({id:"",until:0});
        tell("No confirmation received. Check the saved settings before retrying.");
      }else tell(pending.id?"Reconnecting to confirm your change…":"The paper service is unavailable. Please retry.");
    }finally{if(seq===request.current)load(false);}
  },[letters,pending]);
  useEffect(()=>{
    let stopped=false;
    let timer:ReturnType<typeof setTimeout>;
    async function poll(){
      await refresh();
      if(!stopped)timer=setTimeout(poll,pending.id?2500:30000);
    }
    void poll();
    return ()=>{stopped=true;clearTimeout(timer);request.current++;};
  },[refresh,pending.id]);
  async function save(fields:object,onSaved?:()=>void){
    if(sending||pending.id)return;
    send(true);
    tell("Sending to the paper service…");
    try{
      const result=await call(fields);
      if(!result.id){tell("Please try again.");return;}
      afterSave.current=onSaved;
      wait({id:result.id,until:Date.now()+125000});tell("Waiting for confirmation…");
    }catch(e){tell((e as Error).message);}
    finally{send(false);}
  }
  return {data,loading,refresh,save,message,busy:sending||!!pending.id,tell};
}
