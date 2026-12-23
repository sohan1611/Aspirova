import { campusLabelText } from "@/lib/eligibility";
import type { EligibilityFacts } from "@/lib/types";

export default function CampusBadge({ facts }: { facts?: EligibilityFacts | null }) {
  const campus = facts?.campuses;
  if (!campus) return null;

  return (
    <span className="inline-flex max-w-full rounded-md border border-border px-2 py-0.5 text-xs text-muted-foreground" title={campus.evidence}>
      {campusLabelText(campus.value)}
    </span>
  );
}
