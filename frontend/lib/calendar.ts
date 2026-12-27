export type DeadlinePrecision = "minute" | "day" | "month" | "unknown";

export interface DeadlineEvent {
  slug: string;
  title: string;
  deadline: string;
  url: string;
  estimated: boolean;
  precision?: DeadlinePrecision;
  timezone?: string | null;
}

export const DEFAULT_DEADLINE_ZONE = "Asia/Kolkata";

export function deadlineDate(deadline: string | Date, timezone = DEFAULT_DEADLINE_ZONE): string {
  if (typeof deadline === "string" && /^\d{4}-\d{2}-\d{2}$/.test(deadline)) return deadline;
  return new Intl.DateTimeFormat("sv-SE", {
    timeZone: timezone, year: "numeric", month: "2-digit", day: "2-digit",
  }).format(new Date(deadline));
}

export function deadlineTimeLabel(deadline: string, timezone = DEFAULT_DEADLINE_ZONE): string {
  const formatter = new Intl.DateTimeFormat(
    timezone.startsWith("America/") ? "en-US" : "en-GB",
    { timeZone: timezone, hour: "2-digit", minute: "2-digit", hourCycle: "h23", timeZoneName: "short" },
  );
  const date = new Date(deadline);
  const name = timezone === DEFAULT_DEADLINE_ZONE ? "IST" : timezone === "Etc/GMT+12" ? "AoE" : null;
  return formatter.formatToParts(date)
    .map((part) => part.type === "timeZoneName" && name ? name : part.value).join("");
}

/** True when the reader's own clock already shows the source's time. */
export function isLocalDeadlineZone(deadline: string, timezone = DEFAULT_DEADLINE_ZONE): boolean {
  const clock = (timeZone?: string) => new Intl.DateTimeFormat("en-GB", { timeZone, dateStyle: "short", timeStyle: "short" }).format(new Date(deadline));
  return clock() === clock(timezone);
}

export function localDeadlineTime(deadline: string): string {
  return new Intl.DateTimeFormat("en-GB", {
    day: "numeric", month: "short", hour: "2-digit", minute: "2-digit",
    hourCycle: "h23", timeZoneName: "short",
  }).format(new Date(deadline));
}

export function isDeadlineReminder(event: DeadlineEvent): boolean {
  return event.precision === "month" || event.precision === "unknown";
}

function timestamp(date: Date): string {
  return date.toISOString().replace(/[-:]/g, "").replace(/\.\d{3}/, "");
}

function eventFields(event: DeadlineEvent) {
  const end = new Date(event.deadline);
  const reminder = isDeadlineReminder(event);
  const allDay = reminder || event.precision === "day";
  if (!Number.isFinite(end.getTime()) || event.precision === "unknown") return null;
  const zone = event.timezone;
  if (event.precision === "minute" && !zone) return null;
  if (allDay) {
    const officialDay = deadlineDate(event.deadline, event.timezone ?? undefined);
    const day = reminder ? `${officialDay.slice(0, 7)}-01` : officialDay;
    const next = new Date(`${day}T00:00:00Z`);
    next.setUTCDate(next.getUTCDate() + 1);
    return {
      start: day.replaceAll("-", ""),
      end: next.toISOString().slice(0, 10).replaceAll("-", ""),
      summary: reminder ? `Check: ${event.title} expected deadline (tentative)` : `Deadline: ${event.title}`,
      description: ["Check the official cutoff time on the source page", event.url].filter(Boolean).join("\n"),
      allDay,
      zone: null,
    };
  }
  return {
    start: timestamp(new Date(end.getTime() - 30 * 60 * 1000)),
    end: timestamp(end),
    summary: `${event.estimated ? "Estimated deadline" : "Deadline"}: ${event.title}`,
    description: [event.precision === "minute" && zone ? `Source timezone: ${zone}` : "", event.url].filter(Boolean).join("\n"),
    allDay,
    zone: event.precision === "minute" ? zone : null,
  };
}

export function googleCalendarUrl(event: DeadlineEvent): string | null {
  const fields = eventFields(event);
  if (!fields) return null;
  const params = new URLSearchParams({
    action: "TEMPLATE", text: fields.summary,
    dates: `${fields.start}/${fields.end}`, details: fields.description,
  });
  if (fields.zone) params.set("ctz", fields.zone);
  return `https://calendar.google.com/calendar/render?${params.toString()}`;
}

function escapeText(value: string): string {
  return value.replace(/\\/g, "\\\\").replace(/;/g, "\\;").replace(/,/g, "\\,").replace(/\r\n|\r|\n/g, "\\n");
}

function foldLine(line: string): string {
  const encoder = new TextEncoder();
  let result = "";
  let octets = 0;
  for (const character of line) {
    const length = encoder.encode(character).length;
    if (octets + length > 75) {
      result += "\r\n ";
      octets = 1;
    }
    result += character;
    octets += length;
  }
  return result;
}

export function buildIcs(event: DeadlineEvent): string | null {
  const fields = eventFields(event);
  if (!fields) return null;
  const dateParameter = fields.allDay ? ";VALUE=DATE" : "";
  return [
    "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Aspirova//Deadlines//EN",
    "CALSCALE:GREGORIAN",
    ...(fields.zone ? [`X-WR-TIMEZONE:${escapeText(fields.zone)}`] : []),
    "BEGIN:VEVENT",
    `UID:${escapeText(event.slug)}@aspirova.org`, `DTSTAMP:${timestamp(new Date())}`,
    `DTSTART${dateParameter}:${fields.start}`, `DTEND${dateParameter}:${fields.end}`,
    `SUMMARY:${escapeText(fields.summary)}`, `DESCRIPTION:${escapeText(fields.description)}`,
    ...(event.url ? [`URL:${event.url}`] : []), "BEGIN:VALARM", "TRIGGER:-P1D", "ACTION:DISPLAY",
    `DESCRIPTION:${escapeText(fields.summary)}`, "END:VALARM", "END:VEVENT", "END:VCALENDAR",
  ].map(foldLine).join("\r\n") + "\r\n";
}
