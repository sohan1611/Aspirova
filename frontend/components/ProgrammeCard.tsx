import { CalendarDays, ExternalLink, Timer } from "lucide-react";
import HoverPrefetchLink from "@/components/HoverPrefetchLink";
import DeadlineTime from "@/components/calendar/DeadlineTime";
import { deadlineDate } from "@/lib/calendar";
import { formatDateUtc } from "@/lib/date";
import CompanyFavicon from "@/components/CompanyFavicon";
import DeadlineSwitch from "@/components/DeadlineSwitch";
import GatedExternalLink from "@/components/GatedExternalLink";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { formatProgrammeCategory, getProgrammeStatusDisplay, programmeClosingPrecision, programmePath } from "@/lib/programmes";
import { safeExternalUrl } from "@/lib/safeUrl";
import type { ProgrammeListItem } from "@/lib/types";

export default function ProgrammeCard({ programme }: { programme: ProgrammeListItem }) {
  const status = getProgrammeStatusDisplay(programme.current_edition, programme.typical_window);
  const open = status.tone === "primary";
  const officialUrl = safeExternalUrl(programme.url);
  const edition = programme.current_edition;
  const precision = programmeClosingPrecision(edition);
  const closesAt = edition?.closes_at;
  const zone = edition?.closes_timezone ?? undefined;
  const now = new Date();
  const closingDay = closesAt && (precision === "day" || precision === "minute")
    ? deadlineDate(closesAt, zone) : null;
  const days = closingDay ? (Date.parse(closingDay) - Date.parse(deadlineDate(now, zone))) / 86_400_000 : null;
  // Cached cards close on the reader's clock once the deadline passes (REL-04).
  const deadline = open ? closesAt : null;
  const path = programmePath(programme.slug);
  const initials = programme.name.trim().split(/\s+/).slice(0, 2).map((word) => word[0]).join("").toUpperCase();
  const detailsButton = <Button asChild variant="outline" className="min-h-11 w-full"><HoverPrefetchLink href={path}>View programme<span className="sr-only">: {programme.name}</span></HoverPrefetchLink></Button>;

  return (
    <article className={`flex min-w-0 flex-col rounded-lg [overflow-wrap:anywhere] border border-border bg-card p-5 ${open ? "border-t-[3px] border-t-success" : ""}`}>
      {open && <p className="mb-3 flex items-center gap-1.5 text-xs font-semibold"><DeadlineSwitch deadline={deadline} expired="Closed"><span className="text-success">● Open now</span></DeadlineSwitch></p>}
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 className="break-words font-serif text-xl font-bold leading-tight">
            <HoverPrefetchLink href={path} className="inline-flex min-h-11 items-center hover:text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">{programme.name}</HoverPrefetchLink>
          </h2>
          <p className="mt-1 text-sm text-muted-foreground">{programme.organiser}</p>
        </div>
        {programme.company?.logo_url || programme.company?.domain ? (
          <CompanyFavicon company={programme.company} size={40} />
        ) : (
          <span className="flex size-10 shrink-0 items-center justify-center rounded border border-border bg-secondary text-sm font-semibold" aria-hidden="true">{initials}</span>
        )}
      </div>
      <div className="mt-5 flex flex-wrap gap-2">
        <Badge variant="secondary" className="max-w-full rounded-md bg-accent text-accent-foreground whitespace-normal">{formatProgrammeCategory(programme.category)}</Badge>
        {programme.country && <Badge variant="outline" className="max-w-full rounded-md whitespace-normal">{programme.country}</Badge>}
      </div>
      <div className="mt-5 border-t border-border pt-4">
        <p className="flex items-center gap-1.5 text-xs font-medium uppercase tracking-wide text-muted-foreground"><CalendarDays className="size-3.5" aria-hidden="true" />Application window</p>
        <p className="mt-2 text-sm leading-6"><DeadlineSwitch deadline={deadline} expired="Closed">{status.text.charAt(0).toUpperCase() + status.text.slice(1)}</DeadlineSwitch></p>
        {closingDay && closesAt && <p className="mt-2 text-sm text-muted-foreground">
          <Timer className="mr-1 inline size-4" aria-hidden="true" />
          <DeadlineSwitch deadline={deadline} expired="Deadline passed">
            Closes {formatDateUtc(closingDay)}
            {precision === "minute" && <> at <DeadlineTime deadline={closesAt} timezone={zone} /></>}
            {days !== null && days >= 0 && Date.parse(closesAt) > now.getTime() && ` · ${days === 0 ? "today" : `${days} ${days === 1 ? "day" : "days"} left`}`}
          </DeadlineSwitch>
        </p>}
      </div>
      <p className="mt-3 line-clamp-2 text-sm leading-6 text-muted-foreground">{programme.description?.trim() || "Programme details vary by annual edition; verify dates and eligibility on the official page."}</p>
      <div className="mt-auto pt-5">
        {open && officialUrl ? <div className="min-h-[5.75rem]">
          <DeadlineSwitch deadline={deadline} expired={detailsButton}>
            <GatedExternalLink asButton href={officialUrl} className="min-h-11 w-full">Apply now<ExternalLink className="size-4" aria-hidden="true" /></GatedExternalLink>
            <HoverPrefetchLink href={path} className="mt-1 flex min-h-11 items-center justify-center text-sm font-medium text-primary underline-offset-4 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">Details<span className="sr-only"> for {programme.name}</span></HoverPrefetchLink>
          </DeadlineSwitch>
        </div> : detailsButton}
      </div>
    </article>
  );
}
