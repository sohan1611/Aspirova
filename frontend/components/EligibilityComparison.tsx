"use client";

import { compareEligibility, hasComparisonDetails, prefersLocation, type ReaderDetails } from "@/lib/eligibilityComparison";
import { useEligibilityAccount } from "@/lib/useEligibilityAccount";
import type { EligibilityFacts } from "@/lib/types";

type Props = { facts?: EligibilityFacts | null; details: ReaderDetails };

export function EligibilityMatchChip({ facts, details, location }: Props & { location?: string | null }) {
  const result = compareEligibility(facts, details);
  const tone = result.state === "conflict" ? "border-warning/40 bg-warning/10 text-foreground" : "border-border bg-muted text-muted-foreground";
  const reason = result.state === "unknown" && prefersLocation(location, details.preferred_locations)
    ? "In a place you prefer" : result.reason;
  return <p className={"w-fit rounded-md border px-2 py-1 text-xs " + tone}>{reason}</p>;
}

export default function ListingEligibilityComparison({ facts }: Pick<Props, "facts">) {
  const { account } = useEligibilityAccount();
  const details = account?.details;
  if (!details || !hasComparisonDetails(details)) return null;
  const result = compareEligibility(facts, details);
  return (
    <section aria-label="Compared with your details" className="my-4 space-y-3">
      <EligibilityMatchChip facts={facts} details={details} />
      <details>
        <summary className="cursor-pointer text-sm font-medium">Compared with your details</summary>
        <ul className="mt-2 space-y-2 text-sm text-muted-foreground">
          {result.dimensions.map(({ key, reason, quote }) => (
            <li key={key}>
              <p>{reason}</p>
              {quote && <q className="block break-words">{quote}</q>}
            </li>
          ))}
        </ul>
      </details>
    </section>
  );
}
