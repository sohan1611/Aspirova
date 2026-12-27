const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export interface CareerEntry {
  id: string;
  kind: "opens" | "closes" | "listing" | "task";
  title: string;
  context: string | null;
  date: string;
  at: string | null;
  timezone: string | null;
  precision: "day" | "minute";
  past: boolean;
  path: string;
  programme_slug: string | null;
  edition_year: number | null;
  opportunity_slug: string | null;
  task_id: number | null;
  source_key: string | null;
}

export interface UndatedEntry {
  id: string;
  kind: "programme" | "listing";
  title: string;
  reason: "estimate" | "month" | "rolling" | "not_announced" | "no_deadline";
  month: string | null;
  programme_slug: string | null;
  opportunity_slug: string | null;
  context: string | null;
}

export interface CareerCalendar {
  items: CareerEntry[];
  undated: UndatedEntry[];
  reminders_enabled: boolean;
  feed: { created_at: string | null };
}

export interface PreparationTask {
  id: number | null;
  key: string | null;
  kind: "document" | "skill" | "eligibility" | "own";
  label: string;
  basis: "official" | "suggested" | "own";
  detail: string | null;
  source_url: string | null;
  reviewed_on: string | null;
  note: string | null;
  due_on: string | null;
  done: boolean;
  updated_since_done: boolean;
  withdrawn: boolean;
}

export interface PreparationList {
  programme_slug: string;
  programme_name: string;
  edition_year: number;
  tasks: PreparationTask[];
}

export type TaskChanges = Partial<Pick<PreparationTask, "note" | "due_on" | "done">> & { title?: string };

/** The server's own words for limits; anything else gets a plain sentence. */
export class CareerCalendarError extends Error {
  readonly status: number;
  constructor(message: string, status: number) { super(message); this.status = status; }
}

async function request(path: string, token: string | null, init: { method?: string; body?: unknown; signal?: AbortSignal } = {}): Promise<Response> {
  const timeout = AbortSignal.timeout(20_000);
  const response = await fetch(`${API_URL}${path}`, {
    method: init.method ?? "GET",
    headers: {
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...(init.body === undefined ? {} : { "Content-Type": "application/json" }),
    },
    body: init.body === undefined ? undefined : JSON.stringify(init.body),
    cache: "no-store",
    signal: init.signal ? AbortSignal.any([init.signal, timeout]) : timeout,
  });
  if (response.ok) return response;
  if (response.status === 401 || response.status === 403) throw new CareerCalendarError("Your session has expired. Sign in again.", response.status);
  if (response.status === 409) {
    const detail: unknown = (await response.json().catch(() => null))?.detail;
    throw new CareerCalendarError(typeof detail === "string" ? `${detail}.` : "You've reached the limit for this list.", 409);
  }
  if (response.status === 429) throw new CareerCalendarError("That was a lot of changes at once. Try again in a minute.", 429);
  throw new CareerCalendarError("Please try again.", response.status);
}

const preparationPath = (slug: string, year: number) => `/career-calendar/programmes/${encodeURIComponent(slug)}/${year}`;

export async function getCareerCalendar(token: string, signal?: AbortSignal): Promise<CareerCalendar> {
  const data: CareerCalendar = await (await request("/career-calendar", token, { signal })).json();
  if (!Array.isArray(data?.items) || !Array.isArray(data?.undated)) throw new CareerCalendarError("Please try again.", 502);
  return data;
}

/** Guests see what the source asks for; a signed-in reader also gets their own ticks and notes. */
export async function getPreparation(slug: string, year: number, token: string | null, signal?: AbortSignal): Promise<PreparationList> {
  const path = token ? preparationPath(slug, year) : `/programme/${encodeURIComponent(slug)}/preparation?year=${year}`;
  const data: PreparationList = await (await request(path, token, { signal })).json();
  if (!Array.isArray(data?.tasks)) throw new CareerCalendarError("Please try again.", 502);
  return data;
}

export async function saveTask(slug: string, year: number, task: Pick<PreparationTask, "id" | "key">, changes: TaskChanges, token: string): Promise<PreparationTask> {
  const response = task.key === null
    ? await request(`/career-calendar/tasks/${task.id}`, token, { method: "PATCH", body: changes })
    : await request(`${preparationPath(slug, year)}/${encodeURIComponent(task.key)}`, token, { method: "PUT", body: changes });
  return response.json();
}

export async function addTask(slug: string, year: number, title: string, dueOn: string | null, token: string): Promise<PreparationTask> {
  return (await request(preparationPath(slug, year), token, { method: "POST", body: { title, due_on: dueOn } })).json();
}

export async function setTaskDone(entry: CareerEntry, done: boolean, token: string): Promise<void> {
  if (entry.programme_slug === null || entry.edition_year === null) return;
  await saveTask(entry.programme_slug, entry.edition_year, { id: entry.task_id, key: entry.source_key }, { done }, token);
}

export async function deleteTask(id: number, token: string): Promise<void> {
  await request(`/career-calendar/tasks/${id}`, token, { method: "DELETE" });
}

export async function createFeed(token: string, createdAt: string | null): Promise<{ created_at: string; url: string }> {
  return (await request("/career-calendar/feed", token, { method: "POST", body: createdAt === null ? undefined : { created_at: createdAt } })).json();
}

export async function revokeFeed(token: string): Promise<void> {
  await request("/career-calendar/feed", token, { method: "DELETE" });
}

export function groupByMonth(items: CareerEntry[]): { month: string; items: CareerEntry[] }[] {
  const groups: { month: string; items: CareerEntry[] }[] = [];
  for (const item of items) {
    const month = item.date.slice(0, 7);
    if (groups.at(-1)?.month !== month) groups.push({ month, items: [] });
    groups.at(-1)!.items.push(item);
  }
  return groups;
}

export function monthName(month: string): string {
  return new Intl.DateTimeFormat("en-GB", { month: "long", year: "numeric", timeZone: "UTC" }).format(new Date(`${month}-01T00:00:00Z`));
}

/** An official calendar day, never shifted into the viewer's own zone. */
export function dayParts(date: string): { weekday: string; day: string; month: string; long: string } {
  const value = new Date(`${date}T00:00:00Z`);
  const part = (options: Intl.DateTimeFormatOptions) => new Intl.DateTimeFormat("en-GB", { ...options, timeZone: "UTC" }).format(value);
  return {
    weekday: part({ weekday: "short" }), day: part({ day: "numeric" }), month: part({ month: "short" }),
    long: part({ weekday: "long", day: "numeric", month: "long", year: "numeric" }),
  };
}

export function undatedReason(item: UndatedEntry): string {
  const month = item.month ? monthName(item.month) : null;
  switch (item.reason) {
    case "month": return month ? `The source gives a month only: ${month}` : "The source gives a month only";
    case "estimate": return item.kind === "listing"
      ? `Estimated${month ? ` around ${month}` : ""}. The listing doesn't confirm a deadline`
      : month ? `Usually around ${month}, going by past years. Not official yet` : "Estimated date. Not confirmed by the source";
    case "rolling": return "Rolling applications with no fixed deadline";
    case "not_announced": return "No confirmed dates yet";
    case "no_deadline": return "No confirmed deadline in the listing";
  }
}
