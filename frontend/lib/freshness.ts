import type { OpportunityListItem } from "@/lib/types";

export type FreshnessData = Pick<OpportunityListItem,
  "last_verified_at" | "freshness" | "freshness_reason" | "stale_after_hours" | "target_after_hours"
>;

export function listingMayHaveClosed(value: FreshnessData, now = Date.now()): boolean {
  if (value.freshness === "stale" || value.freshness === "unconfirmed") return true;
  const verified = value.last_verified_at ? Date.parse(value.last_verified_at) : NaN;
  const elapsed = (now - verified) / 3_600_000;
  return (value.target_after_hours != null && elapsed > value.target_after_hours) ||
    (value.stale_after_hours != null && elapsed > value.stale_after_hours);
}

export function freshnessText(value: FreshnessData, now?: number): string | null {
  const verified = value.last_verified_at ? Date.parse(value.last_verified_at) : NaN;
  if (!Number.isFinite(verified)) {
    if (value.freshness_reason === "age") return "Old posting. Check the source.";
    return value.freshness ? "Last confirmation unknown." : null;
  }
  const elapsedHours = now === undefined ? 0 : Math.max(0, now - verified) / 3_600_000;
  const days = Math.floor(elapsedHours / 24);
  const date = now === undefined ? `on ${new Date(verified).toLocaleDateString("en-GB", {
    day: "numeric", month: "short", year: "numeric", timeZone: "UTC",
  })}` : days === 0 ? "today" : `${days} ${days === 1 ? "day" : "days"} ago`;
  if (value.freshness_reason === "age") return `Last confirmed ${date}. Old posting. Check the source.`;
  if (listingMayHaveClosed(value, now ?? verified)) {
    return `Last confirmed ${date}. It may have closed.`;
  }
  return `Last confirmed ${date}.`;
}

export function relativeFreshnessText(value: FreshnessData): string | null {
  return freshnessText(value, Date.now());
}
