"use client";

import { deadlineTimeLabel, localDeadlineTime } from "@/lib/calendar";
import { useHydrated } from "@/lib/useHydrated";

export default function DeadlineTime({ deadline, timezone }: { deadline: string; timezone?: string | null }) {
  const hydrated = useHydrated();
  return <time dateTime={deadline}>{deadlineTimeLabel(deadline, timezone ?? undefined)}
    {hydrated && ` (your time: ${localDeadlineTime(deadline)})`}
  </time>;
}
