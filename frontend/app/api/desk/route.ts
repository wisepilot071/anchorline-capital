import {getCache} from "@vercel/functions";
import {createHash,createPublicKey,randomBytes,verify} from "node:crypto";
import {verificationKey} from "@/lib/verify-dashboard";

export const dynamic="force-dynamic";
export const preferredRegion="iad1";
const pub = createPublicKey({key:Buffer.concat([Buffer.from("302a300506032b6570032100","hex"),Buffer.from(verificationKey,"base64")]),format:"der",type:"spki"});
const sha=(value:string)=>createHash("sha256").update(value).digest("hex");
const random=()=>randomBytes(32).toString("hex");
const now=()=>Math.floor(Date.now()/1000);
const prefix="paper-desk-v2-";
function reply(data:unknown,status=200){
  const headers=new Headers({"Cache-Control":"private, no-store"});
  return Response.json(data,{status,headers});
}
const error=(message:string,status=400)=>reply({message},status);
export async function POST(req:Request){
  const signature=req.headers.get("x-desk-signature");
  const raw=Buffer.from(await req.arrayBuffer());
  if(raw.length>(signature?650000:4096)) return error("Request too large.",413);
  const cache=getCache();
  const get=async(k:string)=>{const val=await cache.get(prefix+k); return typeof val==="string"?JSON.parse(val):null;};
  const set=(k:string,v:unknown,ttl=600)=>cache.set(prefix+k,JSON.stringify(v),{ttl});
  let b;
  try{ b=JSON.parse(raw.toString()); }catch{return error("Invalid request.");}
  if(!b||typeof b!=="object")return error("Invalid request.");
  if(signature){
    if(!verify(null,Buffer.concat([Buffer.from("paper-desk-v2\n"),raw]),pub,Buffer.from(signature,"base64"))
       || !Number.isSafeInteger(b.stamp) || Math.abs(Date.now()-b.stamp)>45000) return reply({},403);
    const {stamp,items,prefs,receipt,day,letters}=b;
    await set("state",{stamp,items,prefs:{...prefs,note:""},receipt,day},86400);
    if(letters) {
      const sanitize=(v:string)=>v.replace(/\S*#review=\S+|\S+@\S+/gi,"[redacted]")
        .replace(/(https?:\/\/[^\s?#]+)[?#]\S+/gi,"$1");
      await set("letters",letters.filter((r:any)=>["CLOSING","DAILY","STATUS"].includes(r.kind))
        .map(({id,sent,kind,subject,body}:any)=>({id,sent,kind,subject:sanitize(subject),body:sanitize(body)})),86400);
    }
    const cmd=await get("command");
    return reply({command:cmd && cmd.time>now()-120 && cmd.id!==receipt?.id?cmd:null});
  }
  const origin=req.headers.get("origin");
  const expected=process.env.VERCEL_ENV==="production"?"https://anchorline-capital-kappa.vercel.app":new URL(req.url).origin;
  if(origin!==expected || !req.headers.get("content-type")?.startsWith("application/json")) return reply({},403);
  const state=await get("state");
  const online=!!state && Date.now()-state.stamp<60000;
  const {prefs,items,day,receipt}=state||{};
  if(b.op==="read"){
    const letters=b.letters===false?[]:(await get("letters")||[]);
    return reply({online,day:day||"",letters,items:items||{},prefs:{...prefs,note:""},
      receipt:b.pending && b.pending===receipt?.id?receipt:null});
  }
  if(!["format","budget"].includes(b.op))return reply({},403);
  const bucket="write-"+sha(req.headers.get("x-vercel-forwarded-for")||req.headers.get("x-forwarded-for")||"local");
  if(await get(bucket))return error("Please wait a moment before submitting another change.",429);
  if(!online)return error("The service is offline. Nothing was saved.",503);
  const waiting=await get("command");
  if(waiting && waiting.id!==receipt?.id && waiting.time>now()-120)return error("A previous change is still syncing. Try again shortly.",409);
  const base={id:random(),time:now(),op:b.op};
  if(b.op==="budget"){
    if(typeof b.ticker!=="string" || !/^[A-Z][A-Z0-9.\-]{0,8}$/.test(b.ticker) || !Number.isInteger(b.usd) ||
        (b.usd!==0 && (b.usd<1000||b.usd>10000)) || !day || b.day!==day)return error("Check the stock, session and dollar amount.");
    await set("command",{...base,day,ticker:b.ticker,usd:b.usd},120);
  }else if(b.op==="format"){
    const {order,tone,zone,rank,note}=b.prefs||{};
    if(!["summary","trades"].includes(order)||!["warm","brief"].includes(tone)||!["ET","IST"].includes(zone)
       ||!["time","impact"].includes(rank)||typeof note!=="string"||note.length>500)return error("Check the format choices.");
    await set("command",{...base,prefs:{order,tone,zone,rank,note}},120);
  }else return reply({},403);
  await set(bucket,true,10);
  return reply({id:base.id},202);
}
