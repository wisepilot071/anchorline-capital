"use client";
/** Same-origin API client. The bearer token lives in sessionStorage (cleared when the tab closes);
 * it is a signed, expiring token — never an API key. Authorization is enforced by the backend. */
export type Role = "INVESTMENT_HEAD" | "EXECUTIVE_VIEWER" | "FAMILY_VIEWER";
export interface Session { token: string; role: Role; username: string; family_id: string | null }

const KEY = "anchorline.session";

export function getSession(): Session | null {
  if (typeof window === "undefined") return null;
  try { return JSON.parse(sessionStorage.getItem(KEY) || "null"); } catch { return null; }
}
export function setSession(s: Session | null) {
  if (s) sessionStorage.setItem(KEY, JSON.stringify(s)); else sessionStorage.removeItem(KEY);
}
export function homeFor(role: Role): string {
  return role === "INVESTMENT_HEAD" ? "/head" : role === "EXECUTIVE_VIEWER" ? "/executive" : "/family";
}

export class ApiError extends Error { constructor(public status: number, msg: string) { super(msg); } }

async function rawFetch(path: string, init: RequestInit | undefined, token: string | null): Promise<Response> {
  return fetch(path, {
    ...init,
    headers: { "Content-Type": "application/json", ...(token ? { Authorization: `Bearer ${token}` } : {}), ...(init?.headers || {}) },
    cache: "no-store",
  });
}

let opening: Promise<Session> | null = null;
/** Return the current session, opening the view for the current page if there is none (no login page). */
function fitsPage(s: Session, path: string): boolean {
  const v = viewForPath(path);
  return v === "family" ? s.role === "FAMILY_VIEWER"
    : v === "executive" ? s.role !== "FAMILY_VIEWER"
    : s.role === "INVESTMENT_HEAD";
}

export async function ensureSession(): Promise<Session> {
  const s = getSession();
  if (s && fitsPage(s, location.pathname)) return s;
  if (!opening) opening = openView(viewForPath(location.pathname)).finally(() => { opening = null; });
  return opening;
}

export async function api<T = any>(path: string, init?: RequestInit): Promise<T> {
  const isAuth = path.startsWith("/api/auth/");
  let token = isAuth ? getSession()?.token ?? null : (await ensureSession()).token;
  let res = await rawFetch(path, init, token);
  if (res.status === 401 && !isAuth) {
    // expired or invalid session: open a fresh one for this page's view and retry once
    setSession(null);
    token = (await ensureSession()).token;
    res = await rawFetch(path, init, token);
  }
  if (!res.ok) {
    let detail = res.statusText;
    try { detail = (await res.json()).detail || detail; } catch {}
    throw new ApiError(res.status, detail);
  }
  return res.json();
}

export type View = "head" | "executive" | "family";
export function viewForPath(path: string): View {
  return path.startsWith("/family") ? "family" : path.startsWith("/executive") ? "executive" : "head";
}

/** No login page: picking a view returns a role-scoped, read-only session from the backend. */
export async function openView(view: View, familyId?: string | null): Promise<Session> {
  let fid = familyId ?? null;
  if (view === "family" && !fid) {
    const prev = getSession();
    fid = prev?.family_id ?? (await api<{ families: { family_id: string }[] }>("/api/auth/views")).families[0]?.family_id ?? null;
  }
  const s = await api<Session>("/api/auth/view", { method: "POST", body: JSON.stringify({ view, family_id: fid }) });
  setSession(s);
  return s;
}

export async function listFamilies(): Promise<{ family_id: string; name: string }[]> {
  return (await api<{ families: { family_id: string; name: string }[] }>("/api/auth/views")).families;
}
