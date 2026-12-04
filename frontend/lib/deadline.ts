export const COMPETITION_CATEGORIES = new Set(["hackathon", "competition"]);

export function isCompetitionCategory(category: string | null): boolean {
  return category !== null && COMPETITION_CATEGORIES.has(category);
}

export function hasExpiringDeadline(category: string | null): boolean {
  const isCompetition = isCompetitionCategory(category);
  const isInternship = category === "internship";

  return isCompetition || isInternship || category === "job" || category === "scholarship";
}

export function isDeadlinePast(value: string, now = Date.now()): boolean {
  const timestamp = new Date(value).getTime();
  return Number.isFinite(timestamp) && timestamp <= now;
}

export function deadlineRevalidateSeconds(deadline: string | null, maximum: number, now = Date.now()): number {
  const remaining = deadline ? Date.parse(deadline) - now : 0;
  return remaining > 0 ? Math.min(maximum, Math.ceil(remaining / 1000) + 600) : maximum;
}

export function isListingClosed(
  closedAt: string | null,
  deadline: string | null,
  category: string | null,
): boolean {
  if (closedAt) return true;

  return !!deadline && hasExpiringDeadline(category) && isDeadlinePast(deadline);
}

export function closedDeadlineLabel(category: string | null): string {
  return isCompetitionCategory(category)
    ? "Registrations closed"
    : "Applications closed";
}

export function estimatedClosedDeadlineLabel(category: string | null): string {
  return isCompetitionCategory(category)
    ? "Registrations may have closed"
    : "Applications may have closed";
}
