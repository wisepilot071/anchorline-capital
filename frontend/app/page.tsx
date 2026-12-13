"use client";
import { useEffect } from "react";
import { useRouter } from "next/navigation";
import { getSession, homeFor } from "@/lib/api";

/** No login page: open the last-used view, or the investment head's overview. */
export default function Index() {
  const router = useRouter();
  useEffect(() => { const s = getSession(); router.replace(s ? homeFor(s.role) : "/head"); }, [router]);
  return null;
}
