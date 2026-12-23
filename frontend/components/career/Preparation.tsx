"use client";

import { CalendarDays, Loader2, NotebookPen, Plus, Trash2 } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import GatedExternalLink from "@/components/GatedExternalLink";
import HeaderAuth from "@/components/HeaderAuth";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { Textarea } from "@/components/ui/textarea";
import { addTask, CareerCalendarError, dayParts, deleteTask, getPreparation, saveTask, type PreparationTask, type TaskChanges } from "@/lib/careerCalendar";
import { safeExternalUrl } from "@/lib/safeUrl";
import { toast } from "@/lib/toast";
import { useSessionState } from "@/lib/useSession";
import { cn } from "@/lib/utils";

const taskId = (task: PreparationTask) => task.key ?? `own-${task.id}`;
const why = (error: unknown) => error instanceof CareerCalendarError ? error.message : "Please try again.";

function shortDay(date: string): string {
  const { day, month } = dayParts(date);
  return `${day} ${month} ${date.slice(0, 4)}`;
}

function TaskRow({ task, signedIn, busy, onSave, onDelete }: {
  task: PreparationTask; signedIn: boolean; busy: boolean;
  onSave: (changes: TaskChanges) => Promise<boolean>; onDelete: () => void;
}) {
  const id = useId();
  const [editing, setEditing] = useState(false);
  const [note, setNote] = useState("");
  const [due, setDue] = useState("");
  const [title, setTitle] = useState("");
  const sourceUrl = safeExternalUrl(task.source_url);
  const own = task.basis === "own";

  function edit() {
    setNote(task.note ?? "");
    setDue(task.due_on ?? "");
    setTitle(task.label);
    setEditing(true);
  }

  return <li className="py-3 first:pt-0 last:pb-0">
    <div className="flex items-start gap-1">
      {signedIn && <label className="-ml-3 flex size-11 shrink-0 cursor-pointer items-center justify-center">
        <input type="checkbox" className="size-5 accent-primary" checked={task.done} disabled={busy}
          aria-labelledby={`${id}-label`} onChange={(event) => void onSave({ done: event.target.checked })} />
      </label>}
      <div className={cn("min-w-0 flex-1", signedIn && "pt-2.5")}>
        <p id={`${id}-label`} className={cn("break-words text-sm font-medium leading-6", task.done && !task.updated_since_done && "text-muted-foreground line-through")}>{task.label}</p>
        {task.detail && (task.basis === "official"
          ? <p className="mt-0.5 break-words text-xs leading-5 text-muted-foreground">Source says: &ldquo;{task.detail}&rdquo;</p>
          : <p className="mt-0.5 whitespace-pre-wrap break-words text-xs leading-5 text-muted-foreground">{task.detail}</p>)}
        {task.basis === "official" && sourceUrl && <p className="text-xs text-muted-foreground">
          <GatedExternalLink href={sourceUrl} className="inline-flex min-h-11 items-center text-primary underline underline-offset-4 sm:min-h-6">Official source<span className="sr-only"> for {task.label} (opens in a new tab)</span></GatedExternalLink>
          {task.reviewed_on && ` · checked ${shortDay(task.reviewed_on)}`}
        </p>}
        {task.withdrawn && <p className="mt-1 text-xs font-medium">The source no longer lists this. Your notes are kept here.</p>}
        {task.updated_since_done && <p className="mt-1 flex flex-wrap items-center gap-x-2 text-xs font-medium text-warning-foreground dark:text-warning">
          Changed at the source since you ticked it.
          <Button type="button" variant="link" size="xs" className="min-h-11 px-0 sm:min-h-6" disabled={busy} onClick={() => void onSave({ done: true })}>I&apos;ve checked the change</Button>
        </p>}
        {!editing && task.due_on && <p className="mt-1 flex items-center gap-1.5 text-xs text-muted-foreground"><CalendarDays className="size-3.5" aria-hidden="true" />Your date: {shortDay(task.due_on)}</p>}
        {!editing && task.note && <p className="mt-1 whitespace-pre-wrap break-words rounded-md bg-muted/50 px-3 py-2 text-sm leading-6">{task.note}</p>}
        {signedIn && !editing && <div className="-ml-2 flex flex-wrap">
          <Button type="button" variant="ghost" size="xs" className="min-h-11 text-muted-foreground sm:min-h-8" disabled={busy} onClick={edit}><NotebookPen aria-hidden="true" />{task.note || task.due_on ? "Edit" : "Add note or date"}<span className="sr-only">: {task.label}</span></Button>
          {own && <Button type="button" variant="ghost" size="xs" className="min-h-11 text-muted-foreground sm:min-h-8" disabled={busy} onClick={onDelete}><Trash2 aria-hidden="true" />Delete<span className="sr-only">: {task.label}</span></Button>}
        </div>}
        {editing && <form className="mt-2 space-y-3 rounded-lg border border-border bg-muted/20 p-3" onSubmit={(event) => {
          event.preventDefault();
          // Keep what was typed when the save fails.
          void onSave({ note: note.trim() || null, due_on: due || null, ...(own ? { title: title.trim() } : {}) }).then((saved) => { if (saved) setEditing(false); });
        }}>
          {own && <div><label htmlFor={`${id}-title`} className="text-xs font-medium">Task</label><Input id={`${id}-title`} value={title} onChange={(event) => setTitle(event.target.value)} maxLength={160} required className="mt-1" /></div>}
          <div><label htmlFor={`${id}-note`} className="text-xs font-medium">Your note</label><Textarea id={`${id}-note`} value={note} onChange={(event) => setNote(event.target.value)} maxLength={2000} className="mt-1 min-h-20" /></div>
          <div><label htmlFor={`${id}-due`} className="text-xs font-medium">Your own date for this</label><Input id={`${id}-due`} type="date" value={due} min="2020-01-01" max="2100-12-31" onChange={(event) => setDue(event.target.value)} className="mt-1 max-w-52" /></div>
          <div className="flex flex-wrap gap-2">
            <Button type="submit" size="sm" className="min-h-11 sm:min-h-9" disabled={busy || (own && !title.trim())}>{busy ? "Saving…" : "Save"}</Button>
            <Button type="button" size="sm" variant="ghost" className="min-h-11 sm:min-h-9" disabled={busy} onClick={() => setEditing(false)}>Cancel</Button>
          </div>
        </form>}
      </div>
    </div>
  </li>;
}

/** What to get ready for one programme edition: the source's list, our suggestions, the reader's own. */
export default function Preparation({ slug, year, onChange }: { slug: string; year: number; onChange?: () => void }) {
  const { session, resolved } = useSessionState();
  return <PreparationList key={`${session?.user.id ?? "guest"}:${slug}:${year}`} slug={slug} year={year}
    onChange={onChange} token={session?.access_token ?? null} resolved={resolved} />;
}

function PreparationList({ slug, year, onChange, token, resolved }: {
  slug: string; year: number; onChange?: () => void; token: string | null; resolved: boolean;
}) {
  const [state, setState] = useState<{ tasks: PreparationTask[] | null; error: number | null }>({ tasks: null, error: null });
  const [retry, setRetry] = useState(0);
  const [busy, setBusy] = useState<string | null>(null);
  const [title, setTitle] = useState("");
  const [due, setDue] = useState("");
  const read = useRef<AbortController | null>(null);
  const active = useRef(false);
  const fieldId = useId();

  useEffect(() => {
    active.current = true;
    return () => { active.current = false; };
  }, []);

  useEffect(() => {
    if (!resolved) return;
    const controller = new AbortController();
    read.current = controller;
    getPreparation(slug, year, token, controller.signal)
      .then((list) => { if (!controller.signal.aborted) setState({ tasks: list.tasks, error: null }); })
      .catch((error: unknown) => {
        if (!controller.signal.aborted) setState((previous) => ({
          tasks: previous.tasks,
          error: error instanceof CareerCalendarError ? error.status : 0,
        }));
      });
    return () => controller.abort();
  }, [slug, year, token, resolved, retry]);

  const { tasks } = state;
  const failed = state.error !== null && tasks === null;

  function replace(id: string, next: PreparationTask | null) {
    setState((previous) => !previous.tasks ? previous : {
      ...previous,
      tasks: previous.tasks.flatMap((task) => taskId(task) === id ? (next ? [next] : []) : [task]),
    });
  }

  async function change(id: string, work: () => Promise<PreparationTask | null>, failure: string): Promise<boolean> {
    if (busy) return false;
    setBusy(id);
    try {
      const next = await work();
      if (!active.current) return false;
      read.current?.abort();
      replace(id, next?.withdrawn && next.id === null ? null : next);
      onChange?.();
      return true;
    } catch (error) {
      if (active.current) toast.error(`${failure} ${why(error)}`);
      return false;
    } finally {
      setBusy(null);
    }
  }

  async function add() {
    if (!token || busy || !title.trim()) return;
    setBusy("new");
    try {
      const task = await addTask(slug, year, title.trim(), due || null, token);
      if (!active.current) return;
      read.current?.abort();
      setState((previous) => !previous.tasks ? previous : { ...previous, tasks: [...previous.tasks, task] });
      setTitle("");
      setDue("");
      onChange?.();
    } catch (error) {
      if (active.current) toast.error(`Couldn't add your task. ${why(error)}`);
    } finally {
      setBusy(null);
    }
  }

  // This edition has no checklist to offer, which is not an error worth showing.
  if (failed && state.error === 404) return null;

  const groups = (["official", "suggested", "own"] as const).map((basis) => ({ basis, tasks: (tasks ?? []).filter((task) => task.basis === basis) }));
  const copy = {
    official: { heading: "From the official source", note: "Each item quotes the page it came from. This may not be everything the programme asks for, so check the official page too." },
    suggested: { heading: "Suggested by Aspirova", note: "Our ideas, not requirements." },
    own: { heading: "Your own tasks", note: null },
  };

  return <section aria-labelledby={`${fieldId}-heading`} className="space-y-5 rounded-xl border border-border bg-card p-4">
    <div>
      <h3 id={`${fieldId}-heading`} className="text-sm font-semibold">Prepare for {year}</h3>
      {tasks && token && <p className="mt-1 text-xs text-muted-foreground" aria-live="polite">{tasks.filter((task) => task.done).length} of {tasks.length} done</p>}
    </div>
    {failed ? <div className="space-y-2">
      <p role="status" className="text-sm text-muted-foreground">Couldn&apos;t load this checklist.</p>
      <Button type="button" variant="outline" className="min-h-11" onClick={() => setRetry((value) => value + 1)}>Retry</Button>
    </div> : tasks === null ? <div role="status"><span className="sr-only">Loading checklist…</span><Skeleton className="h-5 w-3/4" /><Skeleton className="mt-3 h-5 w-1/2" /></div> : <>
      {groups.map((group) => group.tasks.length > 0 && <div key={group.basis}>
        <h4 className="text-xs font-semibold">{copy[group.basis].heading}</h4>
        {copy[group.basis].note && <p className="mt-0.5 text-xs leading-5 text-muted-foreground">{copy[group.basis].note}</p>}
        <ul className="mt-2 divide-y divide-border">{group.tasks.map((task) => <TaskRow key={taskId(task)} task={task} signedIn={!!token} busy={busy !== null}
          onSave={(changes) => token ? change(taskId(task), () => saveTask(slug, year, task, changes, token), "Couldn't save your change.") : Promise.resolve(false)}
          onDelete={() => { if (token && task.id !== null) { const id = task.id; void change(taskId(task), async () => { await deleteTask(id, token); return null; }, "Couldn't delete your task."); } }} />)}</ul>
      </div>)}
      {token ? <form className="space-y-3 border-t border-border pt-4" onSubmit={(event) => { event.preventDefault(); void add(); }}>
        <div><label htmlFor={`${fieldId}-new`} className="text-xs font-medium">Add your own task</label><Input id={`${fieldId}-new`} value={title} onChange={(event) => setTitle(event.target.value)} maxLength={160} placeholder="Ask for a recommendation letter" className="mt-1" /></div>
        <div className="flex flex-wrap items-end gap-3">
          <div><label htmlFor={`${fieldId}-new-due`} className="text-xs font-medium">Date (optional)</label><Input id={`${fieldId}-new-due`} type="date" min="2020-01-01" max="2100-12-31" value={due} onChange={(event) => setDue(event.target.value)} className="mt-1 max-w-52" /></div>
          <Button type="submit" variant="outline" className="min-h-11" disabled={busy !== null || !title.trim()}>{busy === "new" ? <Loader2 className="animate-spin" aria-hidden="true" /> : <Plus aria-hidden="true" />}Add task</Button>
        </div>
      </form> : <div className="flex flex-wrap items-center justify-between gap-3 border-t border-border pt-4">
        <p className="min-w-0 flex-1 basis-48 text-sm text-muted-foreground">Sign in to tick these off and add your own notes, dates and tasks.</p>
        <HeaderAuth triggerLabel="Sign in" triggerClassName="min-h-11" />
      </div>}
    </>}
  </section>;
}
