"use client";

import { AlertCircle, Bell } from "lucide-react";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import HeaderAuth from "@/components/HeaderAuth";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardDescription, CardFooter, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { getNotifications, markNotificationsRead } from "@/lib/api";
import { formatDate } from "@/lib/date";
import {
  NOTIFICATIONS_READ_EVENT,
  notifyNotificationsRead,
  type NotificationsReadDetail,
} from "@/lib/notificationEvents";
import type { NotificationItem, NotificationsResponse } from "@/lib/types";
import { useSession } from "@/lib/useSession";
import { cn } from "@/lib/utils";

function NotificationRow({
  item,
  onMarkRead,
  disabled,
}: {
  item: NotificationItem;
  onMarkRead: (id: number) => void;
  disabled: boolean;
}) {
  const href = item.type === "career_reminder" ? "/my-calendar" : item.programme_slug
    ? `/programme/${encodeURIComponent(item.programme_slug)}`
    : item.opportunity_slug ? `/opportunity/${encodeURIComponent(item.opportunity_slug)}` : null;
  const safety = item.type === "saved_safety";
  const billing = item.type === "subscription_activated" || item.type === "subscription_payment_failed";

  return (
    <article
      className={cn(
        "flex gap-3 rounded-lg border border-border bg-card px-4 py-4 shadow-soft transition-colors sm:px-5",
        !item.read && "border-primary/30 bg-primary/[0.035]",
      )}
    >
      <div className="mt-1.5 flex size-2 shrink-0 items-center justify-center" aria-hidden="true">
        {!item.read && <span className="size-2 rounded-full bg-primary" />}
      </div>
      <div className="min-w-0 flex-1">
        <div className="flex flex-col gap-1 sm:flex-row sm:items-start sm:justify-between sm:gap-4">
          <h2 className="font-medium text-foreground">
            {!item.read && <span className="sr-only">Unread: </span>}
            {href ? <Link href={href} className="hover:underline">{item.title}</Link> : item.title}
            {safety && <Badge variant="destructive" className="ml-2">Safety</Badge>}
            {billing && <Badge variant="secondary" className="ml-2">Billing</Badge>}
          </h2>
          <time dateTime={item.created_at} className="shrink-0 text-xs text-muted-foreground sm:pt-0.5">
            {formatDate(item.created_at)}
          </time>
        </div>
        {item.body && <p className="mt-1 text-sm leading-6 text-muted-foreground">{item.body}</p>}
        {!item.read && (
          <Button
            type="button"
            variant="ghost"
            size="sm"
            className="mt-2 -ml-2"
            aria-label={`Mark read: ${item.title}`}
            disabled={disabled}
            onClick={() => onMarkRead(item.id)}
          >
            Mark read
          </Button>
        )}
      </div>
    </article>
  );
}

function NotificationsSkeleton() {
  return (
    <section className="mt-10" aria-busy="true" aria-label="Loading notifications">
      <span className="sr-only" role="status">
        Loading notifications…
      </span>
      <div className="space-y-3" aria-hidden="true">
        {Array.from({ length: 5 }).map((_, index) => (
          <div key={index} className="rounded-lg border border-border bg-card px-4 py-4 shadow-soft sm:px-5">
            <Skeleton className="h-4 w-40" />
            <Skeleton className="mt-3 h-4 w-full max-w-2xl" />
            <Skeleton className="mt-2 h-4 w-3/4 max-w-xl" />
          </div>
        ))}
      </div>
    </section>
  );
}

function NotificationCentre({ accessToken, userId }: { accessToken: string; userId: string }) {
  const [unreadOnly, setUnreadOnly] = useState(false);
  const [requestKey, setRequestKey] = useState(0);
  const [page, setPage] = useState<NotificationsResponse | null>(null);
  const [loadError, setLoadError] = useState(false);
  const [action, setAction] = useState<"more" | "mark" | null>(null);
  const [actionError, setActionError] = useState("");
  const revision = useRef(0);

  useEffect(() => {
    let cancelled = false;
    const currentRevision = revision.current;
    getNotifications(accessToken, { unreadOnly })
      .then((response) => {
        if (!cancelled && revision.current === currentRevision) setPage(response);
      })
      .catch(() => {
        if (!cancelled && revision.current === currentRevision) setLoadError(true);
      });
    return () => {
      cancelled = true;
    };
  }, [accessToken, requestKey, unreadOnly]);

  function reload() {
    revision.current += 1;
    setPage(null);
    setLoadError(false);
    setAction(null);
    setActionError("");
    setRequestKey((current) => current + 1);
  }

  useEffect(() => {
    function handleRead(event: Event) {
      const detail = (event as CustomEvent<NotificationsReadDetail>).detail;
      if (detail.userId === userId && detail.ids === undefined) reload();
    }
    window.addEventListener(NOTIFICATIONS_READ_EVENT, handleRead);
    return () => window.removeEventListener(NOTIFICATIONS_READ_EVENT, handleRead);
  }, [userId]);

  async function loadMore() {
    const before = page?.next_cursor;
    if (!before || action) return;
    const currentRevision = revision.current;
    setAction("more");
    setActionError("");
    try {
      const next = await getNotifications(accessToken, { before, unreadOnly });
      if (revision.current !== currentRevision) return;
      setPage((current) => current && { ...next, items: [...current.items, ...next.items] });
    } catch {
      if (revision.current === currentRevision) {
        setActionError("We couldn't load more notifications. Try again.");
      }
    } finally {
      if (revision.current === currentRevision) setAction(null);
    }
  }

  async function markRead(id: number) {
    if (action) return;
    const currentRevision = revision.current;
    const ids = [id];
    setAction("mark");
    setActionError("");
    try {
      const { unread } = await markNotificationsRead(accessToken, ids);
      notifyNotificationsRead({ userId, unread, ids });
      if (revision.current !== currentRevision) return;
      setPage((current) => {
        if (!current) return current;
        const items = unreadOnly
          ? current.items.filter((item) => item.id !== id)
          : current.items.map((item) => item.id === id ? { ...item, read: true } : item);
        return { ...current, items, unread };
      });
    } catch {
      if (revision.current === currentRevision) {
        setActionError("We couldn't mark this notification as read. Try again.");
      }
    } finally {
      if (revision.current === currentRevision) setAction(null);
    }
  }

  function setFilter(nextUnreadOnly: boolean) {
    if (nextUnreadOnly === unreadOnly) return;
    setUnreadOnly(nextUnreadOnly);
    reload();
  }

  return (
    <>
      <div role="group" aria-label="Filter notifications" className="mt-8 flex gap-2">
        <Button type="button" size="sm" variant={unreadOnly ? "outline" : "default"}
          aria-pressed={!unreadOnly} disabled={action !== null} onClick={() => setFilter(false)}>
          All
        </Button>
        <Button type="button" size="sm" variant={unreadOnly ? "default" : "outline"}
          aria-pressed={unreadOnly} disabled={action !== null} onClick={() => setFilter(true)}>
          Unread
        </Button>
      </div>

      {loadError ? (
        <Card className="mx-auto mt-6 max-w-xl text-center shadow-soft" role="alert">
          <CardHeader>
            <AlertCircle className="mx-auto size-9 text-destructive" aria-hidden="true" />
            <CardTitle className="font-serif text-2xl">We couldn&apos;t load your notifications</CardTitle>
            <CardDescription>Check your connection and try again.</CardDescription>
          </CardHeader>
          <CardFooter className="justify-center">
            <Button type="button" onClick={reload}>Retry</Button>
          </CardFooter>
        </Card>
      ) : !page ? (
        <NotificationsSkeleton />
      ) : (
        <section className="mt-6 space-y-3" aria-label="Notifications">
          {page.items.length === 0 && !page.next_cursor && (
            <div className="flex flex-col items-center rounded-lg border border-border bg-card px-5 py-16 text-center shadow-soft sm:py-20">
              <Bell className="size-6 text-muted-foreground" aria-hidden="true" />
              <h2 className="mt-5 font-serif text-xl font-bold text-foreground">
                {unreadOnly ? "No unread notifications." : "No notifications yet."}
              </h2>
            </div>
          )}
          {page.items.map((item) => (
            <NotificationRow key={item.id} item={item} disabled={action !== null} onMarkRead={(id) => void markRead(id)} />
          ))}
          {actionError && <p role="alert" className="text-sm text-destructive">{actionError}</p>}
          {page.next_cursor && (
            <Button type="button" variant="outline" disabled={action !== null} onClick={() => void loadMore()}>
              {action === "more" ? "Loading…" : "Load more"}
            </Button>
          )}
        </section>
      )}
    </>
  );
}

export default function NotificationsPage() {
  const session = useSession();

  return (
    <main className="mx-auto w-full max-w-[1680px] px-4 py-10 sm:px-6 sm:py-14 lg:px-10 xl:px-12">
      <header className="max-w-3xl">
        <p className="eyebrow">Alerts</p>
        <h1 className="mt-3 font-serif text-4xl font-bold leading-tight tracking-tight text-foreground sm:text-5xl">
          Notifications
        </h1>
        <p className="mt-4 max-w-2xl text-sm leading-6 text-muted-foreground sm:text-base sm:leading-7">
          Keep up with the opportunities and career updates that matter to you.
        </p>
      </header>

      {!session ? (
        <Card className="mx-auto mt-10 max-w-xl text-center shadow-soft">
          <CardHeader>
            <Bell className="mx-auto size-9 text-primary" aria-hidden="true" />
            <CardTitle className="font-serif text-2xl">Sign in to see your notifications</CardTitle>
            <CardDescription>
              Your alerts will be waiting whenever you return to Aspirova.
            </CardDescription>
          </CardHeader>
          <CardFooter className="justify-center">
            <HeaderAuth triggerLabel="Sign in" />
          </CardFooter>
        </Card>
      ) : (
        <NotificationCentre
          key={session.access_token}
          accessToken={session.access_token}
          userId={session.user.id}
        />
      )}
    </main>
  );
}
