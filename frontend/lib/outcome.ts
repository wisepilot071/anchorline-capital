import { decisionStatus, reason, strength, verificationStatus, type Tone } from "./plain";
import { human } from "./format";

export function hasScore(o:any) {
  return o?.score != null && o.score !== "" && Number.isFinite(Number(o.score));
}

export function outcome(o:any, e?:any): {label:string,tone:Tone,why:string} {
  const codes:string[] = o?.rejection_codes || [];
  const why = codes.map(reason).join(" · ");
  if (!o) {
    if (e?.verification_state==="VERIFIED") return {label:"Verified",tone:"ok",why:"No trade decision recorded yet."};
    return {...verificationStatus(e?.verification_state),why:e?.rejection_reasons?.map(reason).join(" · ") || "Awaiting evidence checks."};
  }
  if (hasScore(o)) return {...decisionStatus(o.workflow_state),why:why || strength(o.score).label+" opportunity"};
  if (o.workflow_state==="ENRICHMENT_FAILED") return {
    label:"Data check failed",tone:"warn",why:why || "Market data could not be validated."};
  if (o.workflow_state==="ANALYSIS_INCOMPLETE") return {label:"Review incomplete",tone:"warn",
    why:codes[0]?.startsWith("ANALYSIS_INCOMPLETE:") ? human(codes[0].split(":")[1])+" did not return a valid result." : why || "An analyst response was missing or invalid."};
  if (o.workflow_state==="OPPORTUNITY_MONITORING") {
    if(o.proposed_action==="SKIP") return {label:"AI skipped",tone:"info",why:o.decision_rationale || "The AI did not recommend buying."};
    return {label:"Monitoring",tone:"info",why:o.decision_rationale || why || "No buy recommendation to score."};
  }
  return {...decisionStatus(o.workflow_state),why:why || "No final score recorded yet."};
}
