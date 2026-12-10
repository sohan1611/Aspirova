"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState, type ComponentProps } from "react";
import { toast } from "@/lib/toast";
import AuthWidget from "@/components/LazyAuthWidget";
import dynamic from "next/dynamic";
import { useBookmarks } from "@/components/BookmarksProvider";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { pingOpportunityAction } from "@/lib/api";
import { safeExternalUrl } from "@/lib/safeUrl";
import { isAuthPending } from "@/lib/authPending";
import { isAppliedStage } from "@/lib/actionCenter";
import {
  clearPendingApply,
  DAY_MS,
  getPendingApply,
  PENDING_APPLY_KEY,
  recordPendingApply,
} from "@/lib/pendingApply";
import { useSessionState } from "@/lib/useSession";

const DigestSample = dynamic(() => import("@/components/DigestSample"));

const PROMPT_DELAY_MS = 10_000;

interface ApplyLinkProps {
  slug: string;
  href: string;
  children: React.ReactNode;
  size?: ComponentProps<typeof Button>["size"];
  variant?: ComponentProps<typeof Button>["variant"];
  className?: string;
}

export default function ApplyLink({ slug, href, children, size, variant, className }: ApplyLinkProps) {
  const router = useRouter();
  const { session, resolved } = useSessionState();
  const userId = session?.user.id;
  const { ready, statusesReady, status, markApplied } = useBookmarks();
  const [open, setOpen] = useState(false);
  const [prompt, setPrompt] = useState<{ userId: string; slug: string } | null>(null);
  const [applyCount, setApplyCount] = useState(0);
  const [saving, setSaving] = useState(false);
  const bookmarkStatus = status(slug);
  const progressed = isAppliedStage(bookmarkStatus);

  useEffect(() => {
    if (!userId) return;
    const currentUserId = userId;
    let timer: ReturnType<typeof setTimeout>;
    function checkPendingApply() {
      clearTimeout(timer);
      if (document.visibilityState !== "visible") return;
      const at = getPendingApply(currentUserId, slug);
      const age = at === undefined ? Infinity : Date.now() - at;
      const showPrompt = age >= PROMPT_DELAY_MS && age <= DAY_MS;
      setPrompt(showPrompt ? { userId: currentUserId, slug } : null);
      if (age < PROMPT_DELAY_MS) {
        timer = setTimeout(checkPendingApply, PROMPT_DELAY_MS - age);
      } else if (showPrompt) {
        timer = setTimeout(checkPendingApply, DAY_MS - age + 1);
      }
    }
    function onStorage(event: StorageEvent) {
      if (event.key === PENDING_APPLY_KEY || event.key === null) checkPendingApply();
    }
    timer = setTimeout(checkPendingApply, 0);
    document.addEventListener("visibilitychange", checkPendingApply);
    window.addEventListener("storage", onStorage);
    return () => {
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", checkPendingApply);
      window.removeEventListener("storage", onStorage);
    };
  }, [userId, slug, applyCount]);

  function dismissPrompt() {
    if (!userId) return;
    clearPendingApply(userId, slug);
    setPrompt((current) => current?.userId === userId && current.slug === slug ? null : current);
  }

  function shouldGate() {
    if (session) return false;
    // Session still settling for someone who is probably signed in: never block them.
    if (!resolved && isAuthPending()) return false;
    return true;
  }

  function recordApply() {
    void pingOpportunityAction(slug, "apply");
    if (!userId) return;
    recordPendingApply(userId, slug);
    setPrompt(null);
    setApplyCount((count) => count + 1);
  }

  function handleClick(event: React.MouseEvent<HTMLAnchorElement>) {
    if (shouldGate()) {
      event.preventDefault();
      void pingOpportunityAction(slug, "gate");
      setOpen(true);
    } else {
      recordApply();
    }
  }

  async function confirmApplied() {
    if (!userId || saving || !ready || progressed) return;
    setSaving(true);
    try {
      await markApplied(slug);
      dismissPrompt();
      toast.success("Marked as applied", {
        action: {
          label: "View saved",
          onClick: () => router.push("/saved"),
        },
      });
    } catch {
      toast.error("Couldn't mark this as applied. Please try again.");
    } finally {
      setSaving(false);
    }
  }

  // SEC-03: never render a crawled link that is not an absolute http(s) URL.
  const safeHref = safeExternalUrl(href);
  if (!safeHref) {
    return (
      <span className="inline-flex min-h-11 items-center rounded-md border border-border bg-secondary px-4 py-2 text-sm font-medium text-muted-foreground">
        Original link unavailable
      </span>
    );
  }

  return (
    <>
      {/* Keep Doc 04's real source link while gating clicks; Google's policy requires public job details. */}
      <Button size={size} variant={variant} className={className} asChild>
        <a
          href={safeHref}
          target="_blank"
          rel="noopener noreferrer"
          onClick={handleClick}
          onAuxClick={(event) => {
            if (event.button === 1) handleClick(event);
          }}
        >
          {children}
        </a>
      </Button>
      {userId && statusesReady && prompt?.userId === userId && prompt.slug === slug && !progressed && (
        <div className="mt-3 basis-full rounded-lg border border-border bg-card p-4">
          <p className="text-sm font-medium">Did you apply?</p>
          <div className="mt-3 flex flex-wrap gap-2">
            <Button type="button" size="sm" disabled={saving} onClick={() => void confirmApplied()}>
              {saving ? "Saving…" : "Yes, I applied"}
            </Button>
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={saving}
              onClick={dismissPrompt}
            >
              Not yet
            </Button>
          </div>
        </div>
      )}
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="max-h-[calc(100dvh-2rem)] grid-rows-[auto_minmax(0,1fr)]">
          <DialogHeader>
            <DialogTitle>{session ? "You're signed in" : "Sign in to apply"}</DialogTitle>
            <DialogDescription>
              {session
                ? "Continue to the original listing to apply."
                : "It's free and takes a few seconds. We'll bring you straight back to this job."}
            </DialogDescription>
          </DialogHeader>
          {session ? (
            <Button asChild>
              <a
                href={safeHref}
                target="_blank"
                rel="noopener noreferrer"
                onClick={() => {
                  recordApply();
                  setOpen(false);
                }}
                onAuxClick={(event) => {
                  if (event.button === 1) {
                    recordApply();
                    setOpen(false);
                  }
                }}
              >
                {children}
              </a>
            </Button>
          ) : (
            <div className="min-h-0 overflow-y-auto">
              <AuthWidget />
              {open && <DigestSample />}
            </div>
          )}
        </DialogContent>
      </Dialog>
    </>
  );
}
