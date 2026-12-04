"use client";

import { buildIcs, googleCalendarUrl, isDeadlineReminder, type DeadlineEvent } from "@/lib/calendar";
import { Button } from "@/components/ui/button";

export default function AddToCalendar({ event, expanded = false }: { event: DeadlineEvent; expanded?: boolean }) {
  const google = googleCalendarUrl(event);
  if (!google) return null;
  const reminder = isDeadlineReminder(event);
  const label = reminder ? "Reminder to check" : expanded ? "Add deadline to calendar" : "Add to calendar";
  function download() {
    const ics = buildIcs(event);
    if (!ics) return;
    const blob = new Blob([ics], { type: "text/calendar;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `${event.slug}-deadline.ics`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  if (expanded) return <section className="space-y-2" aria-label={label}>
    <h3 className="text-sm font-semibold">{label}</h3>
    <div className="flex flex-wrap gap-2">
      <Button variant="outline" className="min-h-11" asChild><a href={google} target="_blank" rel="noopener noreferrer">Google Calendar</a></Button>
      <Button variant="outline" className="min-h-11" onClick={download}>Download .ics</Button>
    </div>
  </section>;

  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-2 text-xs text-muted-foreground">
      <span>{label}:</span>
      <a href={google} target="_blank" rel="noopener noreferrer" className="underline underline-offset-4 hover:text-foreground">
        Google Calendar
      </a>
      <button type="button" onClick={download} className="underline underline-offset-4 hover:text-foreground">
        Download .ics
      </button>
    </div>
  );
}
