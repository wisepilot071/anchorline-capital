export const n = (v: any): number | null => (v === null || v === undefined || v === "" ? null : Number(v));

export function usd(v: any, digits = 2): string {
  const x = n(v);
  if (x === null || Number.isNaN(x)) return "—";
  return x.toLocaleString("en-US", { style: "currency", currency: "USD", minimumFractionDigits: digits, maximumFractionDigits: digits });
}
export function pct(v: any, digits = 2, ratio = true): string {
  const x = n(v);
  if (x === null || Number.isNaN(x)) return "—";
  return `${(ratio ? x * 100 : x).toFixed(digits)}%`;
}
export function qty(v: any): string {
  const x = n(v);
  return x === null ? "—" : x.toLocaleString("en-US", { maximumFractionDigits: 4 });
}
export function signClass(v: any): string {
  const x = n(v);
  return x === null ? "" : x > 0 ? "gain" : x < 0 ? "loss" : "";
}
/** Times are always labelled with their zone (IST for the family office, ET for the market). */
export function when(iso: string | null | undefined, zone: "IST" | "ET" = "IST"): string {
  if (!iso) return "—";
  const d = new Date(iso);
  const tz = zone === "IST" ? "Asia/Kolkata" : "America/New_York";
  return d.toLocaleString("en-GB", { timeZone: tz, day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" }) + " " + zone;
}
export function day(iso: string | null | undefined): string {
  if (!iso) return "—";
  return new Date(iso + (iso.length === 10 ? "T12:00:00Z" : "")).toLocaleDateString("en-GB", { day: "2-digit", month: "short", year: "numeric" });
}
export function ago(ms: number | null): string {
  if (ms === null) return "never";
  const s = Math.round((Date.now() - ms) / 1000);
  return s < 60 ? `${s}s ago` : `${Math.round(s / 60)}m ago`;
}
export const human = (s: string | null | undefined) => (s ? s.replace(/_/g, " ").toLowerCase().replace(/^\w/, (c) => c.toUpperCase()) : "—");
/** Signed currency for gains and losses: +$1.20 / −$1.20. */
export function signedUsd(v: any, digits = 2): string {
  const x = n(v);
  if (x === null || Number.isNaN(x)) return "—";
  const s = usd(Math.abs(x), digits);
  return x > 0 ? `+${s}` : x < 0 ? `−${s}` : s;
}
/** Calendar date in New York (the trading day) for an ISO timestamp. */
export function nyDate(iso: string | null | undefined): string {
  if (!iso) return "";
  return new Date(iso).toLocaleDateString("en-CA", { timeZone: "America/New_York" });
}
export function nyDay(iso: string | null | undefined): string {
  if (!iso) return "—";
  return new Date(iso).toLocaleDateString("en-GB", { timeZone: "America/New_York", weekday: "short", day: "2-digit", month: "short" });
}
