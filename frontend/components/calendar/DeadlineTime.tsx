"use client";

import { deadlineTimeLabel, isLocalDeadlineZone, localDeadlineTime } from "@/lib/calendar";
import { useHydrated } from "@/lib/useHydrated";

export default function DeadlineTime({ deadline, timezone }: { deadline: string; timezone?: string | null }) {
  const hydrated = useHydrated();
  return <time dateTime={deadline}>{deadlineTimeLabel(deadline, timezone ?? undefined)}
    {hydrated && !isLocalDeadlineZone(deadline, timezone ?? undefined) && ` (your time: ${localDeadlineTime(deadline)})`}
  </time>;
}
