import { getCache } from "@vercel/functions";
import { createHash, createDecipheriv, createPublicKey, verify } from "node:crypto";
import { gunzipSync } from "node:zlib";
import { verificationKey } from "@/lib/verify-dashboard";

export const dynamic = "force-dynamic";
export const preferredRegion = "iad1";
const key = createPublicKey({key: Buffer.concat([Buffer.from("302a300506032b6570032100","hex"), Buffer.from(verificationKey,"base64")]),format:"der",type:"spki"});
const reply = (data: unknown, status=200) => Response.json(data,{status,headers:{"Cache-Control":"private, no-store"}});
const path = (req: Request) => new URL(req.url).pathname.slice(5);
const views = {head:"INVESTMENT_HEAD",executive:"EXECUTIVE_VIEWER",family:"FAMILY_VIEWER"};
const unpack = (payload:string) => JSON.parse(gunzipSync(Buffer.from(payload,"base64"),{maxOutputLength:8_000_000}).toString());
export async function POST(req: Request) {
  if (path(req)==="auth/view") {
    const {view} = await req.json();
    if (!Object.prototype.hasOwnProperty.call(views,view)) return reply({detail:"Unknown view"},400);
    return reply({role:views[view as keyof typeof views],username:view,token:"",family_id:view==="family"?"sample":null});
  }
  if(path(req)==="feedback"){
    const {code,prefs}=await req.json();
    if(typeof code!=="string" || !/^[a-f0-9]{64}$/.test(code)) return reply({},403);
    const keyBytes=Buffer.from(code,"hex");
    const digest=createHash("sha256").update(keyBytes).digest("hex");
    const cache=getCache();
    const raw=await cache.get("paper-v1");
    if(typeof raw!=="string") return reply({},503);
    const report=unpack(raw).pages["head/email"].reports.find((r:{digest:string})=>r.digest===digest);
    if(!report) return reply({},403);
    const box=Buffer.from(report.sealed,"base64");
    const cipher=createDecipheriv("aes-256-gcm",keyBytes,box.subarray(0,12));
    cipher.setAuthTag(box.subarray(-16));
    const body=Buffer.concat([cipher.update(box.subarray(12,-16)),cipher.final()]).toString();
    if(prefs){
      const {tone,zone,order}=prefs;
      if(!["warm","brief"].includes(tone)||!["summary","trades"].includes(order)||!["ET","IST"].includes(zone)) return reply({},400);
      await cache.set("closing-format-v1",{tone,zone,order},{ttl:604800});
      return reply({saved:true});
    }
    return reply({body,subject:report.subject,prefs:await cache.get("closing-format-v1")});
  }
  if(path(req)!=="publish") return reply({},404);
  const data=Buffer.from(await req.arrayBuffer());
  if(data.length>1400000 || !verify(null,data,key,Buffer.from(req.headers.get("x-signature")||"","base64"))) return reply({},403);
  const stamp=unpack(data.toString()).stamp;
  if(!Number.isSafeInteger(stamp)||Math.abs(Date.now()-stamp)>180000) return reply({detail:"Expired update"},400);
  const cache=getCache();
  await cache.set("paper-v1",data.toString(),{ttl:86400});
  return reply({stamp});
}
export async function GET(req: Request){
  const p=path(req);
  if(p==="auth/views") return reply({families:[{family_id:"sample",name:"Family 01 · representative"}]});
  const raw=await getCache().get("paper-v1");
  if(typeof raw!=="string") return reply({detail:"Waiting for a signed portfolio update. Please refresh shortly."},503);
  const {stamp,pages}=unpack(raw);
  if(!Object.prototype.hasOwnProperty.call(pages,p)) return reply({detail:"This record is private or unavailable."},404);
  if(p==="head/pipeline") {
    for(const o of pages[p].opportunities) {
      const detail=pages["head/decision/"+o.opportunity_id];
      const final=detail?.proposals?.find((x:{decision_id:string})=>x.decision_id===o.final_decision_id);
      if(final) {
        o.proposed_action=final.proposed_action;
        o.decision_rationale=final.payload?.decision_rationale;
      }
    }
  }
  if(p==="sync") pages[p].published_at = new Date(stamp).toISOString();
  if(p==="ready" && Date.now()-stamp>300000) return reply({status:"stale",stamp},503);
  return reply(pages[p]);
}
