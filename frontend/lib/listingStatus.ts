import { describeApply, describeVerification, destinationFacts } from "@/lib/applyDestination";
import { formatDate } from "@/lib/date";
import {
  closedDeadlineLabel,
  estimatedClosedDeadlineLabel,
  hasExpiringDeadline,
  isDeadlinePast,
  isListingClosed,
} from "@/lib/deadline";
import { listingTimestamp, sourceDateLabel } from "@/lib/listingDates";
import type { OpportunityDetail } from "@/lib/types";

/**
 * Whether a listing still takes applications, and the label for each state it can show.
 * This reads the clock, so call it once per render and share the result.
 */
export function listingStatus(opportunity: OpportunityDetail) {
  const { category, closed_at, deadline, deadline_confidence, is_stale, status } = opportunity;
  const withdrawn = status === "withdrawn" || !!opportunity.safety;
  const expires = hasExpiringDeadline(category);
  const closedByDeadline = expires && !!deadline && isDeadlinePast(deadline);
  const closed = withdrawn || status === "expired" || isListingClosed(closed_at, deadline, category);
  const closureIsEstimated = !closed_at && closedByDeadline && deadline_confidence !== "explicit";

  return {
    withdrawn,
    closed,
    // Preserve the Binding age flag; newer APIs add verification staleness.
    stale: (is_stale || opportunity.freshness === "stale") && !closed,
    /** The deadline to count down to, or null when none applies. */
    applicationDeadline: expires && !closed ? deadline : null,
    closedLabel: closureIsEstimated ? estimatedClosedDeadlineLabel(category) : closedDeadlineLabel(category),
    staleLabel: is_stale ? estimatedClosedDeadlineLabel(category) : "Check the source",
    /** Replaces the Apply button if the deadline passes while the page is open. */
    expiryLabel: deadline_confidence === "explicit"
      ? closedDeadlineLabel(category)
      : estimatedClosedDeadlineLabel(category),
  };
}

/** When the source posted a listing, and when Aspirova first found it and last saw it open. */
export function listingDateText(opportunity: OpportunityDetail) {
  const sourceDate = listingTimestamp(opportunity.posted_at) === null ? null : opportunity.posted_at;
  const posted = sourceDate
    ? `${sourceDateLabel(opportunity.posted_at_kind)} ${formatDate(sourceDate, "long")}`
    : null;
  const firstFound = `Aspirova first found this listing on ${formatDate(opportunity.first_seen_at, "long")}`;
  // A cached page can predate a newer check, so state the date and judge nothing.
  const confirmationDate = listingTimestamp(opportunity.last_verified_at);
  const confirmation = confirmationDate === null
    ? null
    : `Seen open at its source on ${formatDate(new Date(confirmationDate), "long")}.`;

  return { posted, firstFound, confirmation };
}

/** The button labels and captions around Apply, worded for where the listing sends people. */
export function listingActionText(
  opportunity: OpportunityDetail,
  status: Pick<ReturnType<typeof listingStatus>, "withdrawn" | "closed" | "stale">,
  dates: ReturnType<typeof listingDateText>,
) {
  const target = [
    opportunity.destination,
    opportunity.company?.name,
    destinationFacts(opportunity.destination_facts),
  ] as const;
  const apply = describeApply(...target);
  const verification = describeVerification(...target);
  const expiryCaption = opportunity.deadline_confidence === "explicit"
    ? `This deadline has passed. ${verification.closedCaption}`
    : `This estimated deadline may be wrong. ${verification.closedCaption}`;
  const closedCaption = opportunity.closed_at || opportunity.status === "expired"
    ? `The source listing appears to be closed. ${verification.closedCaption}`
    : expiryCaption;

  let caption = apply.caption;
  if (status.withdrawn) caption = "Review the safety warning above before taking any action.";
  else if (status.closed) caption = closedCaption;
  else if (status.stale) caption = verification.caption;

  return {
    applyLabel: apply.buttonLabel,
    verifyLabel: verification.buttonLabel,
    caption,
    /** Replaces the caption if the deadline passes while the page is open. */
    expiryCaption,
    staleCaption: opportunity.is_stale
      ? `${dates.posted ?? dates.firstFound}, over 10 months ago. Check the source for its current status. ${verification.statusCaption}`
      : verification.statusCaption,
  };
}
