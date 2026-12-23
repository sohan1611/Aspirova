import type { ProgrammeListItem } from "@/lib/types";
import { deadlineDate } from "./calendar";

export type ProgrammeWindow = {
  kind: "confirmed" | "typical";
  /** Calendar months, inclusive, numbered January = 1 through December = 12. */
  segments: [number, number][];
  label: string;
  status?: string;
};

const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
const MONTH_PATTERN = MONTHS.join("|").toLowerCase();
const OPENS_MONTH = new RegExp(`\\bopens?\\s+(?:in\\s+)?(${MONTH_PATTERN})\\b(?:\\s*(?:or|and|to|-)\\s*(${MONTH_PATTERN})\\b)?`);

function segments(start: number, end: number): [number, number][] {
  return start <= end ? [[start, end]] : [[start, 12], [1, end]];
}

function typical(start: number, end: number): ProgrammeWindow {
  return {
    kind: "typical",
    segments: segments(start, end),
    label: `Usually ${MONTHS[start - 1]}${start === end ? "" : ` to ${MONTHS[end - 1]}`}`,
  };
}

/** Uses only dates or explicit seasonal prose; never infers an application window from work dates. */
export function programmeWindow(programme: Pick<ProgrammeListItem, "current_edition" | "typical_window">, now: Date = new Date()): ProgrammeWindow | null {
  const edition = programme.current_edition;
  if (edition?.opens_at) {
    const opens = new Date(edition.opens_at);
    const closes = edition.closes_at ? new Date(edition.closes_at) : opens;
    if (!Number.isFinite(opens.getTime()) || !Number.isFinite(closes.getTime()) || closes < opens) return null;
    // An opening day is stored as midnight in India, which is still the day before in UTC.
    const openDay = deadlineDate(opens);
    const start = Number(openDay.slice(5, 7));
    const end = Number(deadlineDate(closes, edition.closes_timezone ?? undefined).slice(5, 7));
    const date = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", timeZone: "UTC" }).format(new Date(openDay));
    return {
      kind: edition.status === "expected" ? "typical" : "confirmed",
      segments: segments(start, end),
      label: edition.status === "open" ? "Open now" : edition.status === "announced" ? `${opens.getTime() < now.getTime() ? "Opened" : "Opens"} ${date}` : edition.status === "closed" ? "Closed" : edition.status.replace(/_/g, " "),
      status: edition.status,
    };
  }

  const text = programme.typical_window?.toLowerCase() ?? "";
  const explicit = OPENS_MONTH.exec(text);
  if (explicit) {
    const start = MONTHS.findIndex((month) => month.toLowerCase() === explicit[1]) + 1;
    const end = explicit[2] ? MONTHS.findIndex((month) => month.toLowerCase() === explicit[2]) + 1 : start;
    return typical(start, end);
  }
  if (/\bturn of the year\b/.test(text)) return typical(12, 1);
  if (/\b(?:early part of the year|earlier part of the year|early in the year)\b/.test(text)) return typical(1, 3);
  if (/\bin the winter\b/.test(text)) return typical(12, 2);
  if (/\blate in the year\b/.test(text)) return typical(10, 12);
  if (/\bin (?:the )?autumn\b/.test(text)) return typical(9, 11);
  if (/\bsecond half of the year\b/.test(text)) return typical(7, 12);
  if (/\bmiddle of the year\b/.test(text)) return typical(5, 7);
  return null;
}
