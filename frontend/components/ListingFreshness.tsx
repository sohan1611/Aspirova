"use client";

import { useDeferredValue } from "react";
import { Badge } from "@/components/ui/badge";
import { formatDateUtc } from "@/lib/date";
import { isPublicationKind, listingAgeInDays, listingTimestamp, relativeListingAge, sourceDateLabel } from "@/lib/listingDates";
import type { PostedAtKind } from "@/lib/types";
import { useHydrated } from "@/lib/useHydrated";

interface ListingFreshnessProps {
  postedAt: string | null;
  postedAtKind?: PostedAtKind | null;
  lastSeenAt: string;
  absoluteText: string;
}

export default function ListingFreshness({ postedAt, postedAtKind, lastSeenAt, absoluteText }: ListingFreshnessProps) {
  // Deferred: the switch to relative text renders as a low-priority, yielding
  // update instead of joining the hydration task, which kept a long task
  // on phones across twenty cards.
  const hydrated = useDeferredValue(useHydrated(), false);
  const postedTimestamp = listingTimestamp(postedAt);
  const timestamp = postedTimestamp ?? listingTimestamp(lastSeenAt);
  if (timestamp === null) return null;
  const value = (postedTimestamp === null ? null : postedAt) ?? lastSeenAt;
  const label = postedTimestamp === null ? "Seen" : sourceDateLabel(postedAtKind);
  const absolute = value === (postedAt ?? lastSeenAt) ? absoluteText : formatDateUtc(value);
  const title = `${label === "Seen" ? "Last seen" : label} on ${absolute}`;
  const invalidPostedDate = postedAt !== null && postedTimestamp === null;
  const days = hydrated && !invalidPostedDate ? listingAgeInDays(timestamp) : null;
  const isNew = postedTimestamp !== null && isPublicationKind(postedAtKind) && days !== null && days >= 0 && days < 7;

  return (
    <span className="tnum inline-flex min-w-0 items-center gap-1.5 text-xs text-muted-foreground">
      {isNew && <Badge className="bg-accent text-accent-foreground">New</Badge>}
      <time className="min-w-0 truncate" dateTime={value} title={title}>
        {label} {days === null ? absolute : relativeListingAge(days)}
      </time>
    </span>
  );
}
