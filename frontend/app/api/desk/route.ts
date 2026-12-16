import {getCache} from "@vercel/functions";
import {createHash,createPublicKey,randomBytes,verify} from "node:crypto";
import {verificationKey} from "@/lib/verify-dashboard";

export const dynamic="force-dynamic";
export const preferredRegion="iad1";
const pub = createPublicKey({key:Buffer.concat([Buffer.from("302a300506032b6570032100","hex"),Buffer.from(verificationKey,"base64")]),format:"der",type:"spki"});
const sha=(value:string)=>createHash("sha256").update(value).digest("hex");
const random=()=>randomBytes(32).toString("hex");
const now=()=>Math.floor(Date.now()/1000);
const prefix="owner-desk-v1-";
const cookie=(name:string,value:string,age:number)=>`__Host-${name}=${value}; Path=/; HttpOnly; Secure; SameSite=Strict; Max-Age=${age}`;
function reply(data:unknown,status=200,set?:string){
  const headers=new Headers({"Cache-Control":"private, no-store"});
  if(set) headers.set("Set-Cookie",set);
  return Response.json(data,{status,headers});
}
const error=(message:string,status=400)=>reply({message},status);
const read=(req:Request,name:string)=>(req.headers.get("cookie")||"").split(/;\s*/).find(c=>c.startsWith("__Host-"+name+"="))?.split("=")[1]||"";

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
    if(!verify(null,Buffer.concat([Buffer.from("owner-desk-v1\n"),raw]),pub,Buffer.from(signature,"base64"))
       || !Number.isSafeInteger(b.stamp) || Math.abs(Date.now()-b.stamp)>45000) return reply({},403);
    const {stamp,owner,items,prefs,receipt,day,proof,letters}=b;
    await set("state",{stamp,owner,items,prefs,receipt,day},3600);
    if(letters)await set("letters",letters,86400);
    if(proof && proof.until>now() && !(await get("used-"+proof.nonce))) await set("proof-"+proof.nonce,proof,600);
    const [login,cmd]=await Promise.all([get("login"),get("command")]);
    return reply({login:login && login.time>now()-120 && login.nonce!==proof?.nonce && !(await get("proof-"+login.nonce)) && !(await get("used-"+login.nonce)) ? login:null,
      command:cmd && cmd.time>now()-120 && cmd.id!==receipt?.id?cmd:null});
  }
  const origin=req.headers.get("origin");
  const expected=process.env.VERCEL_ENV==="production"?"https://anchorline-capital-kappa.vercel.app":new URL(req.url).origin;
  if(origin!==expected || !req.headers.get("content-type")?.startsWith("application/json")) return reply({},403);
  const session=read(req,"anchorline"), sessionKey="session-"+sha(session);
  if(b.op==="logout"){
    if(session) await set(sessionKey,null,1);
    return reply({},200,cookie("anchorline","",0));
  }
  const state=await get("state");
  const online=!!state && Date.now()-state.stamp<60000;
  if(b.op==="login"){
    if(!online)return error("The private service is reconnecting. Try again shortly.",503);
    const nonce=random();
    const owner=sha(String(b.email).trim().toLowerCase());
    if(owner===state.owner){
      const prior=await get("login");
      if(prior && now()-prior.time<180)return error("A code was requested recently. Wait three minutes before trying again.",429);
      await set("login",{nonce,owner,time:now()},180);
    }
    return reply({requested:true},200,cookie("attempt",nonce,600));
  }
  if(b.op==="verify"){
    const nonce=read(req,"attempt");
    const proof=await get("proof-"+nonce);
    if(!nonce || !proof || proof.until<now() || await get("used-"+nonce))return error("Code unavailable or expired. Allow up to a minute for delivery.");
    const count=Number(await get("tries-"+nonce)||0);
    if(count>=5)return error("Too many attempts. Request another code.",429);
    if(sha(nonce+String(b.code).trim().toUpperCase())!==proof.digest){
      await set("tries-"+nonce,count+1,610);
      return error("Check your sign-in code.");
    }
    await set("used-"+nonce,true,650);
    const token=random();
    await set("session-"+sha(token),{until:now()+28800,owner:state?.owner},28800);
    return reply({ok:true},200,cookie("anchorline",token,28800));
  }
  const identity=session && await get(sessionKey);
  const owner=!!identity && identity.until>now() && identity.owner===state?.owner;
  // A recipient link grants access only to its closing letter and format choices.
  let shared=null;
  if(!owner && typeof b.review==="string" && /^[a-f0-9]{64}$/.test(b.review)){
    const digest=createHash("sha256").update(Buffer.from(b.review,"hex")).digest("hex");
    const signed=await cache.get("paper-v1");
    if(typeof signed==="string"){
      const {gunzipSync}=await import("node:zlib");
      shared=JSON.parse(gunzipSync(Buffer.from(signed,"base64"),{maxOutputLength:8000000}).toString())
        .pages["head/email"].reports.find((r:{digest:string})=>r.digest===digest)?.report_id;
    }
  }
  if(!owner && !shared)return reply({locked:true,online},401);
  if(!state)return error("Service unavailable.",503);
  const {prefs,items,day,receipt}=state;
  if(b.op==="read"){
    const letters=(await get("letters")||[]).filter((r:{id:string})=>owner||r.id===shared);
    return reply({owner,online,day,letters,items:owner?items:{},prefs:owner?prefs:{...prefs,note:""},
      receipt:owner||b.pending===receipt?.id?receipt:null});
  }
  if(!online)return error("The service is offline. Nothing was saved.",503);
  const waiting=await get("command");
  if(waiting && waiting.id!==receipt?.id && waiting.time>now()-120)return error("A previous change is still syncing. Try again shortly.",409);
  const base={id:random(),time:now(),op:b.op};
  if(b.op==="budget" && owner){
    if(typeof b.ticker!=="string" || !/^[A-Z][A-Z0-9.\-]{0,8}$/.test(b.ticker) || !Number.isInteger(b.usd) ||
        (b.usd!==0 && (b.usd<1000||b.usd>10000)) || !day || b.day!==day)return error("Check the stock, session and dollar amount.");
    await set("command",{...base,day,ticker:b.ticker,usd:b.usd},120);
  }else if(b.op==="format"){
    const {order,tone,zone,rank,note}=b.prefs||{};
    if(!["summary","trades"].includes(order)||!["warm","brief"].includes(tone)||!["ET","IST"].includes(zone)
       ||!["time","impact"].includes(rank)||typeof note!=="string"||note.length>500)return error("Check the format choices.");
    await set("command",{...base,prefs:{order,tone,zone,rank,note}},120);
  }else return reply({},403);
  return reply({id:base.id},202);
}
