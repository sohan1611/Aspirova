"use client";

import { AlarmClock, CalendarDays, CalendarRange, Copy, Link2, ListChecks, Loader2 } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { ConfirmDialog, SettingsCard } from "@/components/account/primitives";
import DeadlineTime from "@/components/calendar/DeadlineTime";
import Preparation from "@/components/career/Preparation";
import { ListingFailure } from "@/components/ListingFeedback";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import { updateAccount } from "@/lib/api";
import { CareerCalendarError, createFeed, dayParts, getCareerCalendar, groupByMonth, monthName, revokeFeed, setTaskDone, undatedReason, type CareerCalendar as Calendar, type CareerEntry } from "@/lib/careerCalendar";
import { toast } from "@/lib/toast";
import { cn } from "@/lib/utils";

const KIND = { opens: "Applications open", closes: "Applications close", listing: "Saved listing closes", task: "Your task" };
const why = (error: unknown) => error instanceof CareerCalendarError ? error.message : "Please try again.";

function EntryRow({ entry, busy, onDone, onChecklist }: { entry: CareerEntry; busy: boolean; onDone: () => void; onChecklist: () => void }) {
  const { weekday, day, long } = dayParts(entry.date);
  const checklist = entry.programme_slug !== null && entry.edition_year !== null;
  return <li className="flex min-w-0 gap-3 py-4 first:pt-0 last:pb-0 sm:gap-4">
    <time dateTime={entry.at ?? entry.date} className="tnum w-11 shrink-0 text-center">
      <span className="sr-only">{long}</span>
      <span aria-hidden="true" className="block text-xs text-muted-foreground">{weekday}</span>
      <span aria-hidden="true" className="block font-serif text-2xl font-bold leading-7">{day}</span>
    </time>
    <div className="min-w-0 flex-1">
      <p className={cn("text-xs", entry.past ? "font-medium text-destructive-text" : "text-muted-foreground")}>
        {entry.kind === "task" && entry.past ? "Your task, overdue" : KIND[entry.kind]}
        {entry.at && <> at <DeadlineTime deadline={entry.at} timezone={entry.timezone} /></>}
      </p>
      <h3 className="mt-0.5 break-words font-medium leading-6 [overflow-wrap:anywhere]">
        {entry.kind === "task" ? entry.title : <Link href={entry.path} className="underline-offset-4 hover:underline">{entry.title}</Link>}
      </h3>
      {entry.context && <p className="break-words text-sm text-muted-foreground">{entry.context}</p>}
      {checklist && <div className="-ml-2 mt-1 flex flex-wrap gap-1">
        {entry.kind === "task" && <Button type="button" variant="ghost" size="sm" className="min-h-11 sm:min-h-9" disabled={busy} onClick={onDone}>Mark done<span className="sr-only">: {entry.title}</span></Button>}
        <Button type="button" variant="ghost" size="sm" className="min-h-11 sm:min-h-9" onClick={onChecklist}><ListChecks aria-hidden="true" />Checklist<span className="sr-only"> for {entry.kind === "task" ? entry.context : entry.title}</span></Button>
      </div>}
    </div>
  </li>;
}

function PrivateLink({ createdAt, token, onChange }: { createdAt: string | null; token: string; onChange: (createdAt: string | null) => void }) {
  const [link, setLink] = useState<{ created_at: string; url: string } | null>(null);
  const url = link?.created_at === createdAt ? link.url : null;
  const [pending, setPending] = useState<"create" | "revoke" | null>(null);
  const [confirm, setConfirm] = useState<"replace" | "revoke" | null>(null);
  const [copied, setCopied] = useState("");

  async function create() {
    setPending("create");
    try {
      const feed = await createFeed(token, createdAt);
      setLink(feed);
      setCopied("");
      onChange(feed.created_at);
    } catch (error) {
      toast.error(`Couldn't create your calendar link. ${why(error)}`);
    } finally {
      setPending(null);
      setConfirm(null);
    }
  }

  async function revoke() {
    setPending("revoke");
    try {
      await revokeFeed(token);
      setLink(null);
      onChange(null);
      toast.success("Your calendar link is turned off");
    } catch (error) {
      toast.error(`Couldn't turn off your calendar link. ${why(error)}`);
    } finally {
      setPending(null);
      setConfirm(null);
    }
  }

  async function copy() {
    if (!url) return;
    try {
      await navigator.clipboard.writeText(url);
      setCopied("Link copied");
    } catch {
      setCopied("Select the link and copy it");
    }
  }

  return <SettingsCard icon={Link2} title="Private calendar link"
    description="Subscribe in your calendar app. Your app decides how often to check for changes.">
    <div className="space-y-3 text-sm">
      {url ? <>
        <label htmlFor="career-feed-url" className="font-medium">Copy your link now. We can&apos;t show it again.</label>
        <div className="flex flex-col gap-2 sm:flex-row">
          <Input id="career-feed-url" readOnly value={url} onFocus={(event) => event.target.select()} className="min-w-0 font-mono text-xs" />
          <Button type="button" className="min-h-11 shrink-0 sm:min-h-9" onClick={() => void copy()}><Copy aria-hidden="true" />Copy link</Button>
        </div>
        <p role="status" className="text-xs text-muted-foreground">{copied}</p>
        <p className="text-muted-foreground">In Google Calendar on a computer, choose Other calendars, then From URL, and paste it. In Apple Calendar, add a calendar subscription.</p>
      </> : createdAt ? <p className="text-muted-foreground">Your link was created on {dayParts(createdAt.slice(0, 10)).long}. Lost it? Replace it, and the old one stops working.</p> : null}
      <p className="text-muted-foreground">Anyone with the link can see the titles and dates here, so don&apos;t share it. Your notes, name and email are never in it.</p>
      <div className="flex flex-wrap gap-2">
        {createdAt ? <>
          <Button type="button" variant="outline" className="min-h-11" disabled={pending !== null} onClick={() => setConfirm("replace")}>Replace link</Button>
          <Button type="button" variant="ghost" className="min-h-11" disabled={pending !== null} onClick={() => setConfirm("revoke")}>Turn off link</Button>
        </> : <Button type="button" variant="outline" className="min-h-11" disabled={pending !== null} onClick={() => void create()}>{pending && <Loader2 className="animate-spin" aria-hidden="true" />}Create link</Button>}
      </div>
    </div>
    <ConfirmDialog open={confirm !== null} onOpenChange={(open) => { if (!open) setConfirm(null); }}
      title={confirm === "replace" ? "Replace your calendar link?" : "Turn off your calendar link?"}
      description={`Calendars using the current link will stop updating.${confirm === "replace" ? " You'll need to add the new link to them." : " You can create a new one anytime."}`}
      confirmLabel={confirm === "replace" ? "Replace link" : "Turn off link"} pendingLabel="Saving…" pending={pending !== null}
      onConfirm={confirm === "replace" ? create : revoke} />
  </SettingsCard>;
}

export default function CareerCalendar({ token }: { token: string }) {
  const [calendar, setCalendar] = useState<Calendar | null>(null);
  const [loadedAt, setLoadedAt] = useState<number | null>(null);
  const [failed, setFailed] = useState(false);
  const [version, setVersion] = useState(0);
  const [busy, setBusy] = useState(false);
  const [checklist, setChecklist] = useState<{ slug: string; year: number; name: string } | null>(null);
  const [savingReminders, setSavingReminders] = useState(false);
  const opener = useRef<HTMLElement | null>(null);
  const calendarRegion = useRef<HTMLDivElement | null>(null);
  const read = useRef<AbortController | null>(null);
  const reload = useCallback(() => setVersion((value) => value + 1), []);

  useEffect(() => {
    const controller = new AbortController();
    read.current = controller;
    getCareerCalendar(token, controller.signal).then((next) => {
      if (controller.signal.aborted) return;
      setCalendar(next);
      setLoadedAt(Date.now());
      setFailed(false);
    }).catch(() => { if (!controller.signal.aborted) setFailed(true); });
    return () => controller.abort();
  }, [token, version]);

  async function finish(entry: CareerEntry) {
    if (busy || entry.task_id === null) return;
    const trigger = document.activeElement;
    setBusy(true);
    try {
      await setTaskDone(entry, true, token);
      read.current?.abort();
      if (document.activeElement === trigger || document.activeElement === document.body) calendarRegion.current?.focus();
      setCalendar((current) => current && { ...current, items: current.items.filter((item) => item.id !== entry.id) });
      toast.success("Task done");
    } catch (error) {
      toast.error(`Couldn't mark your task done. ${why(error)}`);
    } finally {
      setBusy(false);
    }
  }

  async function toggleReminders(next: boolean) {
    setSavingReminders(true);
    try {
      await updateAccount(token, { notification_prefs: { career_reminders: next } });
      read.current?.abort();
      setCalendar((current) => current && { ...current, reminders_enabled: next });
      toast.success(next ? "Email reminders are on" : "Email reminders are off");
    } catch {
      toast.error("Couldn't save your email reminder setting.");
    } finally {
      setSavingReminders(false);
    }
  }

  if (!calendar) return failed ? <div className="mt-8"><ListingFailure retry={() => { setFailed(false); reload(); }} /></div> : <div className="mt-8 space-y-4" role="status">
    <span className="sr-only">Loading your calendar…</span>
    {[0, 1, 2].map((index) => <Skeleton key={index} className="h-20 w-full rounded-xl" />)}
  </div>;

  const overdue = calendar.items.filter((item) => item.past);
  const groups = groupByMonth(calendar.items.filter((item) => !item.past));
  const empty = calendar.items.length === 0 && calendar.undated.length === 0;
  const row = (entry: CareerEntry) => <EntryRow key={entry.id} entry={entry} busy={busy} onDone={() => void finish(entry)}
    onChecklist={() => {
      if (!entry.programme_slug || !entry.edition_year) return;
      opener.current = document.activeElement as HTMLElement | null;
      setChecklist({ slug: entry.programme_slug, year: entry.edition_year, name: entry.kind === "task" ? entry.context ?? "Programme" : entry.title });
    }} />;

  return <div ref={calendarRegion} tabIndex={-1} role="region" aria-label="Your calendar dates" className="mt-8 grid min-w-0 gap-8 lg:grid-cols-[minmax(0,1fr)_22rem]">
    <div className="min-w-0 space-y-8">
      {failed && <ListingFailure retry={reload} loadedAt={loadedAt} />}
      {empty && <section className="rounded-xl border border-border bg-card px-5 py-12 text-center shadow-soft">
        <CalendarRange className="mx-auto size-8 text-primary" aria-hidden="true" />
        <h2 className="mt-4 font-serif text-xl font-bold">No dates yet</h2>
        <p className="mx-auto mt-2 max-w-md text-sm leading-6 text-muted-foreground">Watch a programme or save a listing, and its dates appear here.</p>
        <div className="mt-5 flex flex-wrap justify-center gap-3">
          <Button asChild className="min-h-11"><Link href="/calendar">Browse the Hiring Calendar</Link></Button>
          <Button asChild variant="outline" className="min-h-11"><Link href="/jobs">Browse opportunities</Link></Button>
        </div>
      </section>}
      {overdue.length > 0 && <section aria-labelledby="career-overdue"><h2 id="career-overdue" className="mb-3 font-serif text-xl font-bold">Overdue</h2><ul className="divide-y divide-border rounded-xl border border-border bg-card p-4 shadow-soft">{overdue.map(row)}</ul></section>}
      {groups.map((group) => <section key={group.month} aria-labelledby={`career-${group.month}`}>
        <h2 id={`career-${group.month}`} className="mb-3 font-serif text-xl font-bold">{monthName(group.month)}</h2>
        <ul className="divide-y divide-border rounded-xl border border-border bg-card p-4 shadow-soft">{group.items.map(row)}</ul>
      </section>)}
      {calendar.undated.length > 0 && <section aria-labelledby="career-undated">
        <h2 id="career-undated" className="font-serif text-xl font-bold">No confirmed date yet</h2>
        <p className="mb-3 mt-1 text-sm text-muted-foreground">These move onto the calendar when the source gives an exact day. They are not in your calendar link.</p>
        <ul className="divide-y divide-border rounded-xl border border-border bg-card p-4 shadow-soft">{calendar.undated.map((item) => <li key={item.id} className="min-w-0 py-3 first:pt-0 last:pb-0">
          <Link className="break-words font-medium underline-offset-4 hover:underline [overflow-wrap:anywhere]" href={item.programme_slug ? `/programme/${encodeURIComponent(item.programme_slug)}` : `/opportunity/${encodeURIComponent(item.opportunity_slug ?? "")}`}>{item.title}</Link>
          {item.context && <p className="break-words text-sm text-muted-foreground">{item.context}</p>}
          <p className="mt-0.5 text-sm text-muted-foreground">{undatedReason(item)}</p>
        </li>)}</ul>
      </section>}
    </div>
    <aside className="min-w-0 space-y-6" aria-label="Calendar settings">
      <SettingsCard icon={AlarmClock} title="Email reminders" action={<Switch checked={calendar.reminders_enabled} disabled={savingReminders} aria-label="Email reminders for career calendar dates" onCheckedChange={(next) => void toggleReminders(next)} />}
        description="One email within 3 days of your own task dates and the confirmed closing dates of programmes you watch. Off unless you turn it on." />
      <PrivateLink createdAt={calendar.feed.created_at} token={token} onChange={(created_at) => {
        read.current?.abort();
        setCalendar((current) => current && { ...current, feed: { created_at } });
      }} />
      <p className="flex items-start gap-2 text-xs leading-5 text-muted-foreground"><CalendarDays className="mt-0.5 size-4 shrink-0" aria-hidden="true" />Dates come from the sources and can change. Check the official page before you rely on one.</p>
    </aside>
    <Dialog open={checklist !== null} onOpenChange={(open) => { if (!open) setChecklist(null); }}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-xl" onCloseAutoFocus={(event) => {
        event.preventDefault();
        (opener.current?.isConnected ? opener.current : calendarRegion.current)?.focus();
      }}>
        <DialogHeader><DialogTitle className="break-words pr-6">{checklist?.name}</DialogTitle><DialogDescription>Your checklist for the {checklist?.year} edition</DialogDescription></DialogHeader>
        {checklist && <Preparation slug={checklist.slug} year={checklist.year} onChange={reload} />}
      </DialogContent>
    </Dialog>
  </div>;
}
