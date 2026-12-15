/** Plain-language labels. Engine states stay exact in the backend; people see what they mean. */
import { human } from "./format";

export type Tone = "ok" | "warn" | "bad" | "info" | "neutral";

/** Where an opportunity stands, in words a non-engineer understands. */
export function decisionStatus(state?: string | null): { label: string; tone: Tone } {
  const s = state || "";
  if (/AUDIT_AND_REPORT_UPDATED|LEARNING_APPLIED|LEARNING_VALIDATED|OUTCOME_EVALUATED|TRADE_COMPLETED/.test(s)) return { label: "Traded · closed", tone: "neutral" };
  if (/POSITION_OPEN|POSITION_MONITORING|FILL_CONFIRMED/.test(s)) return { label: "Holding", tone: "ok" };
  if (/EXIT_REQUIRED|EXIT_ORDER_SUBMITTED|EXIT_RETRY_REQUIRED|EXIT_FILL_CONFIRMED/.test(s)) return { label: "Exiting", tone: "warn" };
  if (/ORDER_SUBMITTED|ORDER_INTENT_CREATED|PRE_EXECUTION_VALIDATED|RISK_APPROVED|SUBMISSION_UNCERTAIN/.test(s)) return { label: "Buying", tone: "info" };
  if (/RECONCILIATION_REQUIRED/.test(s)) return { label: "Checking with broker", tone: "warn" };
  if (/OPPORTUNITY_MONITORING/.test(s)) return { label: "Watching · not traded", tone: "neutral" };
  if (/RISK_REJECTED|POLICY_VERSION_STALE/.test(s)) return { label: "Blocked by risk rules", tone: "bad" };
  if (/CRITIC_REJECTED/.test(s)) return { label: "Rejected by independent review", tone: "bad" };
  if (/EVIDENCE_REJECTED/.test(s)) return { label: "Rejected · evidence insufficient", tone: "bad" };
  if (/SCORE_REJECTED/.test(s)) return { label: "Rejected · too weak", tone: "bad" };
  if (/ORDER_REJECTED/.test(s)) return { label: "Order rejected by broker", tone: "bad" };
  if (/ANALYSIS_INCOMPLETE|ENRICHMENT_FAILED/.test(s)) return { label: "Analysis incomplete · not traded", tone: "warn" };
  if (/REJECTED/.test(s)) return { label: "Rejected", tone: "bad" };
  if (s) return { label: "Being analysed", tone: "info" };
  return { label: "—", tone: "neutral" };
}

export function verificationStatus(state?: string | null): { label: string; tone: Tone } {
  switch (state) {
    case "VERIFIED": return { label: "Verified", tone: "ok" };
    case "PARTIALLY_VERIFIED": return { label: "Needs a second source", tone: "warn" };
    case "VERIFICATION_BLOCKED": return { label: "Sources disagree", tone: "bad" };
    case "STALE": return { label: "Too old to act on", tone: "neutral" };
    case "REJECTED": return { label: "Not verified", tone: "bad" };
    case undefined: case null: case "": return { label: "—", tone: "neutral" };
    default: return { label: human(state), tone: "info" };
  }
}

/** Opportunity strength from the deterministic rubric (≥ 85 eligible, 55–84 monitor, < 55 reject). */
export function strength(score?: string | number | null): { label: string; tone: Tone } {
  if (score === null || score === undefined || score === "") return { label: "Not scored", tone: "neutral" };
  const n = Number(score);
  if (n >= 85) return { label: "Strong", tone: "ok" };
  if (n >= 70) return { label: "Moderate", tone: "warn" };
  if (n >= 55) return { label: "Low priority", tone: "neutral" };
  return { label: "Weak", tone: "neutral" };
}

export function exitReason(r?: string | null): string {
  switch (r) {
    case "TAKE_PROFIT_10_PERCENT": return "Reached the 10% profit target";
    case "STOP_LOSS_10_PERCENT": return "Reached the 10% loss trigger";
    case "MANDATORY_HOLDING_DEADLINE": return "Reached the 3-session holding limit";
    case "VERIFIED_THESIS_INVALIDATION": case "THESIS_INVALIDATED": return "The original news reason no longer held";
    case "AUTHORIZED_CLOSURE_INSTRUCTION": return "Closed on an authorised email instruction";
    case "POLICY_RESTRICTED_TICKER": return "Stock was restricted by a policy change";
    case "SAFETY_REMEDIATION_EXPOSURE": return "Reduced to meet a lower exposure limit";
    case "SAFETY_REMEDIATION": return "Closed to restore a safety limit";
    case "PILOT_FINAL_CLOSE": return "Closed at the end of the pilot";
    case undefined: case null: case "": return "—";
    default: return human(r);
  }
}

const CODES: Record<string, string> = {
  MARKET_DATA_INVALID: "The quote failed price validation. A valid quote is needed before analysis.",
  NO_CREDIBLE_SOURCE: "No source met the reliability requirements.",
  UNSUPPORTED_NUMERICAL_CLAIM: "The source did not support a reported figure.",
  FACT_QUOTE_NOT_IN_SOURCE: "A quoted passage could not be found in the source.",
  TICKER_VALIDATION_FAILED: "The stock listing could not be confirmed.",
  SCORE_MONITOR: "Promising, but below the trading threshold of 85",
  STOCK_EXPOSURE_LIMIT: "Would exceed the per-stock limit",
  CASH_WOULD_BE_NONPOSITIVE: "Would leave too little cash",
  EXIT_DEADLINE_AFTER_PILOT_END: "Could not be exited before the pilot ends",
  NEW_POSITIONS_DISABLED: "New positions are paused",
  INSTRUMENT_RESTRICTED_OR_INVALID: "Stock is restricted or not tradable",
  SECTOR_RESTRICTED_OR_UNKNOWN: "Sector is restricted or unknown",
  STALE_OR_INVALID_QUOTE: "Price data was too old",
  SPREAD_TOO_WIDE: "Price spread too wide to trade safely",
  LIQUIDITY_DATA_MISSING: "Trading volume could not be confirmed",
  SIZE_BELOW_ONE_SHARE: "Position would be smaller than one share",
  EXISTING_POSITION_IN_TICKER: "Already holding this stock",
  OUTSIDE_ENTRY_WINDOW: "Outside the allowed buying hours",
  OUTSIDE_PILOT_WINDOW: "Outside the pilot dates",
  SAFE_MODE_ACTIVE: "System was in safe mode",
  NO_VERIFIED_CATALYST: "No verified news event",
  MARKET_DATA_UNAVAILABLE: "Market data unavailable",
  POLICY_VERSION_STALE: "Trading rules changed during review",
  APPROVAL_EXPIRED: "Approval expired before the order",
  STALE_EVENT: "News was too old",
  NEEDS_INDEPENDENT_CORROBORATION: "Needed a second independent source",
  UNRESOLVED_CONSEQUENTIAL_CONTRADICTION: "Sources disagreed on a material fact",
  FACT_EXTRACTION_FAILED: "Facts could not be confirmed",
  INVALID_EVENT_TIMESTAMP: "Publication time could not be trusted",
};
export function reason(code: string): string { return CODES[code] || human(code); }

export function eventType(t?: string | null): string { return t ? human(t).replace(/\bm a\b/i, "M&A") : "—"; }

export function emailOutcome(state?: string | null): { label: string; tone: Tone } {
  switch (state) {
    case "APPLIED": return { label: "Applied", tone: "ok" };
    case "REJECTED_UNAUTHORIZED": return { label: "Ignored · sender not authorised", tone: "bad" };
    case "REJECTED_SUSPICIOUS": return { label: "Ignored · failed sender checks", tone: "bad" };
    case "REJECTED_UNSAFE": return { label: "Refused · would break a permanent rule", tone: "bad" };
    case "REJECTED_CONFLICT": return { label: "Refused · conflicting instructions", tone: "bad" };
    case "REJECTED_INVALID": return { label: "Refused · not a valid instruction", tone: "bad" };
    case "CLARIFICATION_REQUESTED": return { label: "Asked for clarification", tone: "warn" };
    case "NO_ACTION": return { label: "No change needed", tone: "neutral" };
    case "RECEIVED": case "PROCESSING": return { label: "Processing", tone: "info" };
    default: return { label: human(state) || "—", tone: "info" };
  }
}

export function providerStatus(p: { status?: string; connection_verified?: boolean; mode?: string }): { label: string; tone: Tone } {
  const s = p.status || "";
  if (s === "AWAITING_CREDENTIALS") return { label: "Awaiting credentials", tone: "warn" };
  if (/FAILED|UNAVAILABLE|MISSING/.test(s)) return { label: "Not working", tone: "bad" };
  if (/DEGRADED/.test(s)) return { label: "Degraded", tone: "warn" };
  if (p.mode === "SIMULATION") return { label: "Simulated", tone: "info" };
  if ((s === "HEALTHY" || s === "OK") && p.connection_verified) return { label: "Connected · verified", tone: "ok" };
  if (s === "HEALTHY" || s === "OK") return { label: "Healthy · not yet verified", tone: "info" };
  return { label: human(s) || "Unknown", tone: "neutral" };
}
