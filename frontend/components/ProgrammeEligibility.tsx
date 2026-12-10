import GatedExternalLink from "@/components/GatedExternalLink";
import { programmeEligibility, UNCONFIRMED_ELIGIBILITY } from "@/lib/programmeEligibility";
import { safeExternalUrl } from "@/lib/safeUrl";

export default function ProgrammeEligibility({ value, officialUrl }: {
  value: string | null | undefined; officialUrl: string | null | undefined;
}) {
  const text = programmeEligibility(value);
  const href = safeExternalUrl(officialUrl);
  return text === UNCONFIRMED_ELIGIBILITY && href
    ? <GatedExternalLink href={href} className="inline-flex min-h-11 items-center text-primary underline underline-offset-4 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">{text}<span className="sr-only"> (opens in a new tab)</span></GatedExternalLink>
    : <span>{text}</span>;
}
