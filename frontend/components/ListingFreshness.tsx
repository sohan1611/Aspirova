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
  firstSeenAt?: string | null;
}

export default function ListingFreshness({ postedAt, postedAtKind, firstSeenAt }: ListingFreshnessProps) {
  const hydrated = useDeferredValue(useHydrated(), false);
  const postedTimestamp = listingTimestamp(postedAt);
  const label = sourceDateLabel(postedAtKind);
  const days = hydrated && postedTimestamp !== null ? listingAgeInDays(postedTimestamp) : null;
  const isNew = postedTimestamp !== null && isPublicationKind(postedAtKind) && days !== null && days >= 0 && days < 7;
  const sourceDate = postedAt && postedTimestamp !== null ? formatDateUtc(postedAt) : null;
  const firstFound = firstSeenAt && listingTimestamp(firstSeenAt) !== null ? formatDateUtc(firstSeenAt) : null;

  return (
    <span className="tnum inline-flex min-w-0 flex-wrap items-center gap-x-1.5 text-xs text-muted-foreground">
      {isNew && <Badge className="bg-accent text-accent-foreground">New</Badge>}
      {sourceDate && postedAt ? (
        <time dateTime={postedAt} title={`${label} on ${sourceDate}`}>
          {label} {days === null ? sourceDate : relativeListingAge(days)}
        </time>
      ) : <span>Posted date unknown</span>}
      {!sourceDate && firstFound && firstSeenAt && <time dateTime={firstSeenAt}>First found {firstFound}</time>}
    </span>
  );
}
