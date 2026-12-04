"use client";

import { Bell } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import {
  getNotifications,
  getUnreadCount,
  isSessionExpiredError,
  markNotificationsRead,
} from "@/lib/api";
import { formatDate } from "@/lib/date";
import {
  NOTIFICATIONS_READ_EVENT,
  notifyNotificationsRead,
  type NotificationsReadDetail,
} from "@/lib/notificationEvents";
import type { NotificationItem } from "@/lib/types";
import { useSession } from "@/lib/useSession";

const PREVIEW_LIMIT = 8;
const UNREAD_POLL_INTERVAL_MS = 60_000;

function formatRelativeTime(value: string): string {
  const timestamp = new Date(value).getTime();
  if (Number.isNaN(timestamp)) return "";

  const elapsed = Math.max(0, Date.now() - timestamp);
  const minutes = Math.floor(elapsed / 60_000);

  if (minutes < 1) return "Just now";
  if (minutes < 60) return `${minutes}m ago`;

  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h ago`;

  const days = Math.floor(hours / 24);
  if (days < 7) return `${days}d ago`;

  return formatDate(value);
}

function NotificationPreview({
  notification,
  onNavigate,
}: {
  notification: NotificationItem;
  onNavigate: () => void;
}) {
  const content = (
    <>
      <div className="flex items-start gap-2">
        <span className="min-w-0 flex-1">
          <span className="block truncate text-sm font-medium text-foreground">
            {notification.title}
          </span>
          {notification.body && (
            <span className="mt-0.5 block line-clamp-2 text-xs leading-5 text-muted-foreground">
              {notification.body}
            </span>
          )}
        </span>
        {!notification.read && (
          <>
            <span className="sr-only">Unread</span>
            <span
              aria-hidden="true"
              className="mt-1.5 size-2 shrink-0 rounded-full bg-primary"
            />
          </>
        )}
      </div>
      <span className="mt-2 block text-2xs text-muted-foreground">
        {formatRelativeTime(notification.created_at)}
      </span>
    </>
  );

  const className =
    "block w-full rounded-md px-3 py-3 text-left transition-colors duration-200 ease-premium hover:bg-accent focus-visible:bg-accent focus-visible:outline-none";

  const href = notification.programme_slug
    ? `/programme/${encodeURIComponent(notification.programme_slug)}`
    : notification.opportunity_slug ? `/opportunity/${encodeURIComponent(notification.opportunity_slug)}` : null;
  if (href) {
    return (
      <Link
        href={href}
        onClick={onNavigate}
        className={className}
      >
        {content}
      </Link>
    );
  }

  return <div className={className}>{content}</div>;
}

function SignedInNotificationBell({ accessToken, userId }: { accessToken: string; userId: string }) {
  const [open, setOpen] = useState(false);
  const [unreadCount, setUnreadCount] = useState(0);
  const [notifications, setNotifications] = useState<NotificationItem[] | null>(null);
  const [loadingNotifications, setLoadingNotifications] = useState(false);
  const [loadError, setLoadError] = useState(false);
  const [markingRead, setMarkingRead] = useState(false);
  const notificationRequestRef = useRef(0);
  const openRef = useRef(false);

  const loadNotifications = useCallback(() => {
    const requestId = ++notificationRequestRef.current;
    setLoadingNotifications(true);
    setLoadError(false);

    void getNotifications(accessToken, { limit: PREVIEW_LIMIT })
      .then(({ items }) => {
        if (notificationRequestRef.current === requestId) setNotifications(items);
      })
      .catch(() => {
        if (notificationRequestRef.current === requestId) setLoadError(true);
      })
      .finally(() => {
        if (notificationRequestRef.current === requestId) setLoadingNotifications(false);
      });
  }, [accessToken]);

  useEffect(() => {
    let cancelled = false;
    let interval: number | undefined;
    let unreadRequestId = 0;

    const stopPolling = () => {
      if (interval !== undefined) {
        window.clearInterval(interval);
        interval = undefined;
      }
    };

    const refreshUnreadCount = async () => {
      const requestId = ++unreadRequestId;
      try {
        const { unread } = await getUnreadCount(accessToken);
        if (!cancelled && unreadRequestId === requestId) {
          setUnreadCount(unread);
        }
      } catch (error) {
        if (isSessionExpiredError(error)) {
          // A rejected token is NOT transient - it stays rejected until the
          // session refreshes. Polling on regardless is how one stale tab sent
          // a dead request every minute for seven hours (386 of them, every
          // one forwarded to Supabase and answered 403).
          //
          // Stopping is safe: this effect is keyed on `accessToken`, so it
          // re-runs and resumes polling the moment a refreshed token arrives.
          stopPolling();
          return;
        }
        // Genuinely transient (network blip, 5xx): stay quiet and retry on the
        // next tick, which is what the original catch was written for.
      }
    };

    function handleRead(event: Event) {
      const detail = (event as CustomEvent<NotificationsReadDetail>).detail;
      if (detail.userId !== userId) return;
      setUnreadCount(detail.unread);
      void refreshUnreadCount();
      if (openRef.current) loadNotifications();
    }

    window.addEventListener(NOTIFICATIONS_READ_EVENT, handleRead);
    void refreshUnreadCount();
    interval = window.setInterval(() => {
      void refreshUnreadCount();
    }, UNREAD_POLL_INTERVAL_MS);

    return () => {
      cancelled = true;
      window.removeEventListener(NOTIFICATIONS_READ_EVENT, handleRead);
      stopPolling();
    };
  }, [accessToken, loadNotifications, userId]);

  function handleMarkAllRead() {
    setMarkingRead(true);
    void markNotificationsRead(accessToken)
      .then(({ unread }) => notifyNotificationsRead({ userId, unread }))
      .catch(() => setLoadError(true))
      .finally(() => setMarkingRead(false));
  }

  function handleOpenChange(nextOpen: boolean) {
    openRef.current = nextOpen;
    setOpen(nextOpen);
    if (nextOpen) loadNotifications();
  }

  const unreadLabel = `${unreadCount} unread ${
    unreadCount === 1 ? "notification" : "notifications"
  }`;
  const previewItems = notifications ?? [];

  return (
    <Popover open={open} onOpenChange={handleOpenChange}>
      <PopoverTrigger asChild>
        <Button
          type="button"
          variant="ghost"
          size="icon-sm"
          aria-label="Notifications"
          className="relative bg-accent text-accent-foreground hover:bg-secondary hover:text-foreground"
        >
          <Bell aria-hidden="true" />
          {unreadCount > 0 && (
            <Badge
              aria-hidden="true"
              className="absolute -right-1 -top-1 min-w-4 rounded-full border-2 border-background bg-primary px-1 py-0 text-[10px] leading-3 text-primary-foreground"
            >
              {unreadCount > 99 ? "99+" : unreadCount}
            </Badge>
          )}
        </Button>
      </PopoverTrigger>
      <span className="sr-only" aria-live="polite" aria-atomic="true">
        {unreadLabel}
      </span>
      <PopoverContent
        align="end"
        className="max-h-[min(30rem,var(--radix-popover-content-available-height))] w-[min(24rem,calc(100vw-2rem))] overflow-y-auto p-0"
      >
        <div className="flex items-center justify-between gap-3 border-b border-border px-4 py-3">
          <p className="font-serif text-lg font-semibold text-foreground">Notifications</p>
          <Button
            type="button"
            variant="ghost"
            size="xs"
            disabled={markingRead || unreadCount === 0}
            onClick={handleMarkAllRead}
          >
            Mark all read
          </Button>
        </div>

        <div className="p-1">
          {loadingNotifications ? (
            <p className="px-3 py-8 text-center text-sm text-muted-foreground">Loading alerts…</p>
          ) : loadError ? (
            <p className="px-3 py-8 text-center text-sm text-muted-foreground">
              We couldn&apos;t load your notifications.
            </p>
          ) : previewItems.length === 0 ? (
            <p className="px-3 py-8 text-center text-sm text-muted-foreground">
              You&apos;re all caught up.
            </p>
          ) : (
            previewItems.map((notification) => (
              <NotificationPreview
                key={notification.id}
                notification={notification}
                onNavigate={() => handleOpenChange(false)}
              />
            ))
          )}
        </div>

        <div className="border-t border-border p-2">
          <Link
            href="/notifications"
            onClick={() => handleOpenChange(false)}
            className="block rounded-md px-3 py-2 text-center text-sm font-medium text-primary transition-colors duration-200 ease-premium hover:bg-accent focus-visible:bg-accent focus-visible:outline-none"
          >
            View all
          </Link>
        </div>
      </PopoverContent>
    </Popover>
  );
}

export default function NotificationBell() {
  const session = useSession();

  if (!session) return null;

  return <SignedInNotificationBell key={session.user.id} userId={session.user.id} accessToken={session.access_token} />;
}
