import { deadlineDate, type DeadlinePrecision } from "./calendar";
import { formatDateUtc } from "@/lib/date";
import { isDeadlinePast } from "@/lib/deadline";
import type { ProgrammeEditionItem } from "@/lib/types";

export const PROGRAMME_CATEGORY_LABELS: Record<string, string> = {
  government_exam: "Government exams & recruitment",
  research_internship: "Research internship",
  fellowship: "Fellowship",
  government_internship: "Government internship",
  open_source: "Open source",
  international_research: "International research",
  corporate_research: "Corporate research",
  recurring_competition: "Recurring competition",
  scholarship: "Scholarship",
  conference: "Conference",
  early_career: "Early-career hiring",
};

export const PROGRAMME_CATEGORIES = Object.entries(PROGRAMME_CATEGORY_LABELS).map(
  ([value, label]) => ({ value, label }),
);

export type ProgrammeStatusTone = "primary" | "neutral";

export interface ProgrammeStatusDisplay {
  text: string;
  tone: ProgrammeStatusTone;
}

export function programmeClosingPrecision(edition: Pick<ProgrammeEditionItem, "closes_at" | "closes_precision" | "notes" | "status"> | null | undefined): DeadlinePrecision | null {
  if (!edition?.closes_at) return null;
  if (edition.notes?.includes("calendar_deadline_rolling") && !edition.notes.includes("calendar_exact_closes_at")) return null;
  if (edition.status === "expected") return "month";
  return edition.closes_precision ?? "day";
}

function cleanText(value: string | null | undefined): string | null {
  const trimmed = value?.trim();
  return trimmed || null;
}

export function formatProgrammeCategory(category: string): string {
  return PROGRAMME_CATEGORY_LABELS[category] ?? category.replace(/_/g, " ");
}

export function programmePath(slug: string): string {
  return `/programme/${encodeURIComponent(slug)}`;
}

export function getProgrammeStatusDisplay(
  edition: Pick<ProgrammeEditionItem, "status" | "opens_at" | "closes_at"> | null | undefined,
  typicalWindow: string | null | undefined,
  now: Date = new Date(),
): ProgrammeStatusDisplay {
  const windowText = cleanText(typicalWindow);
  if (!edition) {
    return { text: windowText ?? "Window to be confirmed", tone: "neutral" };
  }

  const status = edition.status === "open" && edition.closes_at && isDeadlinePast(edition.closes_at, now.getTime())
    ? "closed"
    : edition.status;
  switch (status) {
    case "open":
      return { text: "Open now", tone: "primary" };
    case "announced":
      return {
        text: edition.opens_at ? `${new Date(edition.opens_at).getTime() < now.getTime() ? "Opened" : "Opens"} ${formatDateUtc(deadlineDate(edition.opens_at), now)}` : "Announced",
        tone: "neutral",
      };
    case "closed":
      return {
        text: windowText
          ? `Closed - next edition expected ${windowText}`
          : "Closed",
        tone: "neutral",
      };
    case "expected":
      return { text: windowText ?? "Expected", tone: "neutral" };
    case "discontinued":
      return { text: "Discontinued", tone: "neutral" };
    default:
      return {
        text: cleanText(edition.status.replace(/_/g, " ")) ?? "Status to be confirmed",
        tone: "neutral",
      };
  }
}

// Search intent: whole-word tokens that mean "show the research track". Kept
// conservative so broad queries like "internship" alone don't trigger it.
const _RESEARCH_TOKENS = new Set([
  "research",
  "fellowship",
  "fellowships",
  "srfp",
  "surge",
  "vsrp",
  "sfp",
  "ria",
  "iisc",
  "iit",
  "iits",
  "nit",
  "nits",
  "tifr",
  "iiser",
  "iisers",
  "ias",
  "insa",
  "nasi",
]);

/** True when a search query signals interest in the research track. */
export function matchesResearchIntent(query: string | null | undefined): boolean {
  if (!query) return false;
  const q = query.toLowerCase();
  if (q.includes("research intern") || q.includes("summer research")) return true;
  const tokens = q.split(/[^a-z0-9]+/).filter(Boolean);
  return tokens.some((token) => _RESEARCH_TOKENS.has(token));
}
