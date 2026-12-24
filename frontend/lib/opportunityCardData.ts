import type { FeedResultData } from "@/lib/feedQuery";
import type { OpportunityListItem } from "@/lib/types";

const cardMetaKeys = [
  "compensation", "duration_months", "is_online", "job_offer", "mode", "offers_ppi",
  "offers_ppo", "part_time", "participants_count", "prize_text", "register_count",
  "registrations_count", "team_min", "team_size", "timing",
] as const;

export function opportunityCardData(item: OpportunityListItem): OpportunityListItem {
  const {
    slug, title, company, category, source, meta, location, country, is_remote,
    deadline, closed_at, deadline_confidence, posted_at, posted_at_kind, last_seen_at, first_seen_at,
    is_hidden, summary, last_verified_at, freshness, freshness_reason,
    stale_after_hours, target_after_hours, destination_facts, eligibility, role_level, status, safety,
  } = item;
  const applyUrl = "apply_url" in item && typeof item.apply_url === "string" ? { apply_url: item.apply_url } : {};
  const data: OpportunityListItem = {
    ...applyUrl,
    slug, title, company, category, source, location, country, is_remote,
    deadline, closed_at, deadline_confidence, posted_at, posted_at_kind, last_seen_at, first_seen_at,
    is_hidden, summary, last_verified_at, freshness, freshness_reason,
    stale_after_hours, target_after_hours, destination_facts, eligibility, role_level, status, safety,
    meta: meta && Object.fromEntries(cardMetaKeys.filter(key => Object.hasOwn(meta, key)).map(key => [key, meta[key]])),
  };
  // Flight encodes undefined explicitly. Omit optional fields missing in the API.
  for (const key of Object.keys(data) as (keyof OpportunityListItem)[]) {
    if (data[key] === undefined) delete data[key];
  }
  return data;
}

export function feedCardData(data: FeedResultData | null): FeedResultData | null {
  if (!data) return null;
  const { items, total, open_total, loadedAt, expiresAt } = data;
  return { items: items.map(opportunityCardData), total, open_total, loadedAt, expiresAt };
}
