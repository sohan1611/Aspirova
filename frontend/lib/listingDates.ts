import type { PostedAtKind } from "./types";

const HOUR_IN_MS = 60 * 60 * 1000;
const DAY_IN_MS = 24 * HOUR_IN_MS;
const MIN_POSTED_AT = Date.UTC(2000, 0, 1);

export function isPublicationKind(kind: PostedAtKind | null | undefined): boolean {
  return kind == null || kind === "published";
}

export function sourceDateLabel(kind: PostedAtKind | null | undefined): string {
  if (isPublicationKind(kind)) return "Posted";
  if (kind === "updated") return "Updated";
  if (kind === "first_seen") return "First seen";
  return "Source date";
}

export function listingTimestamp(value: string | null | undefined): number | null {
  if (!value) return null;
  const timestamp = Date.parse(value);
  return timestamp >= MIN_POSTED_AT ? timestamp : null;
}

export function listingAgeInDays(timestamp: number, now = Date.now()): number | null {
  const age = now - timestamp;
  return age < -HOUR_IN_MS ? null : Math.floor(age / DAY_IN_MS);
}

export function relativeListingAge(days: number): string {
  if (days <= 0) return "today";
  if (days < 7) return `${days}d ago`;
  if (days < 30) return `${Math.floor(days / 7)}w ago`;
  if (days < 365) return `${Math.floor(days / 30)}mo ago`;
  return `${Math.floor(days / 365)}y ago`;
}
