"use client";

import { useDeferredValue } from "react";
import { deadlineDate } from "@/lib/calendar";
import { useHydrated } from "@/lib/useHydrated";

export default function DeadlineDaysLeft({ deadline, timezone }: { deadline: string; timezone?: string }) {
  if (!useDeferredValue(useHydrated(), false)) return null;
  const now = new Date();
  if (Date.parse(deadline) <= now.getTime()) return null;
  const days = (Date.parse(deadlineDate(deadline, timezone)) - Date.parse(deadlineDate(now, timezone))) / 86_400_000;
  if (days < 0) return null;
  return <>{" \u00b7 "}{days === 0 ? "today" : days + (days === 1 ? " day left" : " days left")}</>;
}
