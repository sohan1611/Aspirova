import Link from "next/link";
import { ArrowUpRight } from "lucide-react";
import DeadlineSwitch from "@/components/DeadlineSwitch";
import GatedExternalLink from "@/components/GatedExternalLink";
import { Badge } from "@/components/ui/badge";
import ProgrammeEligibility from "@/components/ProgrammeEligibility";
import { ProgrammeWatchButton } from "./ProgrammeWatches";
import { calendarEvidenceText, categoryColour, categoryLabel, howToApply, keyDatesText } from "@/lib/hiringCalendar";
import type { CalendarItem } from "@/lib/hiringCalendar";
import { safeExternalUrl } from "@/lib/safeUrl";
import { UNCONFIRMED_ELIGIBILITY } from "@/lib/programmeEligibility";

export const CALENDAR_FOCUS = "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2";
export const CALENDAR_INPUT = `min-h-11 min-w-0 rounded-md border border-input bg-card px-3 text-sm ${CALENDAR_FOCUS}`;

export function CategoryBadge({ item }: { item: CalendarItem }) {
  return <Badge variant="outline" className="max-w-full gap-1.5 whitespace-normal text-left font-normal">
    <span className="size-2 shrink-0 rounded-full" style={{ backgroundColor: categoryColour(item.programme.category) }} aria-hidden="true" />
    {categoryLabel(item.programme.category, item.programme.category_label)}
  </Badge>;
}

export function statusClass(item: CalendarItem): string {
  return item.is_open_now ? "border-success/30 bg-success/10 text-success"
    : item.edition.status === "closed" ? "border-border bg-muted text-muted-foreground"
      : item.edition.basis === "tentative" ? "border-dashed border-border bg-muted/40 text-muted-foreground"
        : "border-primary/25 bg-accent text-primary";
}

export function StatusBadge({ item }: { item: CalendarItem }) {
  // An unreachable page is explained in the evidence line; the dates still decide the status.
  if (item.public_status === "source_closed") {
    return <Badge className="border-border bg-muted text-muted-foreground">Source link closed</Badge>;
  }
  return <DeadlineSwitch
    deadline={applicationDeadline(item)}
    expired={<Badge className="border-border bg-muted text-muted-foreground">Closed</Badge>}
  >
    <Badge className={statusClass(item)}>{item.is_open_now ? "● Open now" : item.edition.status === "closed" ? "Closed" : item.edition.basis === "tentative" ? "Tentative" : "Official"}</Badge>
  </DeadlineSwitch>;
}

export function applicationDeadline(item: CalendarItem): string | null {
  return item.is_open_now && !item.metadata.deadline_rolling ? item.edition.closes_at : null;
}

export function OfficialLink({ item }: { item: CalendarItem }) {
  const url = safeExternalUrl(item.public_status === "source_closed" ? item.confirmation_method?.source_url : item.programme.url);
  if (!url) return <p className="text-xs text-muted-foreground">Application link awaiting confirmation. See how to apply.</p>;
  return <GatedExternalLink asButton href={url} variant={item.is_open_now ? "default" : "outline"} className="min-h-11">
    <DeadlineSwitch deadline={applicationDeadline(item)} expired="Official site">{item.is_open_now ? "Apply now →" : "Official site"}</DeadlineSwitch><ArrowUpRight aria-hidden="true" />
  </GatedExternalLink>;
}

export function HowToApply({ item }: { item: CalendarItem }) {
  return <ol className="list-decimal space-y-2 pl-5 text-sm leading-6 text-muted-foreground">
    {howToApply(item, !!safeExternalUrl(item.programme.url)).map((step, index) => <li key={index} className="whitespace-pre-wrap break-words">{step === UNCONFIRMED_ELIGIBILITY ? <ProgrammeEligibility value={null} officialUrl={item.programme.url} /> : step}</li>)}
  </ol>;
}

export function ItemRow({ item, dateChip, text, onSelect }: {
  item: CalendarItem; dateChip?: string; text?: string; onSelect: (item: CalendarItem) => void;
}) {
  return <div className="min-w-0 overflow-hidden rounded-lg border border-border bg-card">
    <button type="button" onClick={() => onSelect(item)} className={`flex min-h-11 w-full min-w-0 items-start gap-3 p-3 text-left hover:bg-accent/30 sm:gap-4 sm:p-4 ${CALENDAR_FOCUS}`}>
    {dateChip && <span className="mt-0.5 flex min-h-11 w-16 shrink-0 items-center justify-center rounded-md bg-secondary px-1 py-2 text-center text-sm font-semibold">{dateChip}</span>}
    <span className="block min-w-0 flex-1">
      <span className="flex flex-wrap items-start justify-between gap-2">
        <span className="min-w-0 break-words font-semibold leading-6">{item.programme.name}</span>
        <StatusBadge item={item} />
      </span>
      <span className="mt-0.5 block break-words text-xs leading-5 text-muted-foreground">{item.programme.organiser}</span>
      <span className="mt-1.5 block break-words text-sm leading-6">{text ?? keyDatesText(item)}</span>
      <span className="mt-1 block text-xs text-muted-foreground">{calendarEvidenceText(item)}</span>
      <span className="mt-2 block"><CategoryBadge item={item} /></span>
    </span>
    </button>
    <div className="flex min-w-0 flex-wrap items-center justify-between gap-x-4 gap-y-2 border-t border-border px-3 py-2 sm:px-4">
      <Link href={`/programme/${encodeURIComponent(item.programme.slug)}`} prefetch={false}
        aria-label={`Eligibility and full details for ${item.programme.name}`}
        className={`inline-flex min-h-11 items-center rounded text-xs font-medium text-primary underline-offset-4 hover:underline ${CALENDAR_FOCUS}`}>Eligibility and full details</Link>
      <ProgrammeWatchButton slug={item.programme.slug} name={item.programme.name} />
    </div>
  </div>;
}
