export type DeadlineTone = "imminent" | "near" | "far";

export function deadlineTone(deadlineIso: string, now: Date): DeadlineTone | null {
  const deadline = new Date(deadlineIso);
  if (!Number.isFinite(deadline.getTime()) || !Number.isFinite(now.getTime())) {
    return null;
  }

  // Map local calendar dates to UTC day numbers so DST cannot change the gap.
  const days = (
    Date.UTC(deadline.getFullYear(), deadline.getMonth(), deadline.getDate()) -
    Date.UTC(now.getFullYear(), now.getMonth(), now.getDate())
  ) / 86_400_000;
  return deadlineToneForDays(days);
}

export function deadlineToneForDays(days: number): DeadlineTone | null {
  if (days < 0) return null;
  if (days <= 1) return "imminent";
  if (days <= 7) return "near";
  return "far";
}

export const DEADLINE_TONE_TEXT = {
  imminent: "text-red-700",
  near: "text-amber-700",
  far: "text-emerald-700",
} as const;

export const DEADLINE_TONE_SURFACE = {
  imminent: "bg-red-50 border-red-200",
  near: "bg-amber-50 border-amber-200",
  far: "bg-emerald-50 border-emerald-200",
} as const;
