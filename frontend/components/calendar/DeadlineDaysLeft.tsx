"use client";

import { useEffect, useState } from "react";
import { deadlineDate } from "@/lib/calendar";

export default function DeadlineDaysLeft({ deadline, timezone }: { deadline: string; timezone?: string }) {
  const [now, setNow] = useState<number | null>(null);
  useEffect(() => {
    let active = true;
    const update = () => { if (active) setNow(Date.now()); };
    queueMicrotask(update);
    const timer = setInterval(update, 60_000);
    return () => { active = false; clearInterval(timer); };
  }, []);
  if (now === null || Date.parse(deadline) <= now) return null;
  const days = (Date.parse(deadlineDate(deadline, timezone)) - Date.parse(deadlineDate(new Date(now), timezone))) / 86_400_000;
  if (days < 0) return null;
  return <>{" \u00b7 "}{days === 0 ? "today" : days + (days === 1 ? " day left" : " days left")}</>;
}
