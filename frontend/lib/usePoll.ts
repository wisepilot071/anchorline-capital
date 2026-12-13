"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";

/** Polls an endpoint; tracks connectivity and last successful refresh so screens can show
 * "stale" instead of silently displaying old data (spec 34). Pauses while the tab is hidden. */
export function usePoll<T = any>(path: string | null, intervalMs = 15000) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [lastOk, setLastOk] = useState<number | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const load = useCallback(async () => {
    if (!path) return;
    try {
      const d = await api<T>(path);
      setData(d); setError(null); setLastOk(Date.now());
    } catch (e: any) {
      setError(e?.message || "request failed");
    }
  }, [path]);

  useEffect(() => {
    let alive = true;
    const tick = async () => {
      if (!alive) return;
      if (typeof document === "undefined" || document.visibilityState === "visible") await load();
      timer.current = setTimeout(tick, intervalMs);
    };
    tick();
    return () => { alive = false; if (timer.current) clearTimeout(timer.current); };
  }, [load, intervalMs]);

  const stale = lastOk !== null && Date.now() - lastOk > intervalMs * 3;
  return { data, error, lastOk, stale, reload: load };
}
