"use client";

import { useEffect, useEffectEvent, useId, useRef, useState, type ComponentProps, type MouseEvent, type ReactNode } from "react";
import LazyAuthWidget from "@/components/LazyAuthWidget";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { useSessionState } from "@/lib/useSession";

const PROGRAMME_DESCRIPTION = "It's free and takes a few seconds. We'll bring you straight back here.";

interface GatedExternalLinkProps {
  href?: string;
  children: ReactNode;
  className?: string;
  asButton?: boolean;
  size?: ComponentProps<typeof Button>["size"];
  variant?: ComponentProps<typeof Button>["variant"];
  description?: string;
  continueDescription?: string;
  signInExtra?: ReactNode;
  onGate?: () => void;
  onApply?: (userId: string) => void;
}

export default function GatedExternalLink({
  href, children, className, asButton, size, variant,
  description = PROGRAMME_DESCRIPTION,
  continueDescription = "Continue to the official page.",
  signInExtra, onGate, onApply,
}: GatedExternalLinkProps) {
  const { session, resolved } = useSessionState();
  const gateId = useId();
  const anchorRef = useRef<HTMLAnchorElement>(null);
  const [open, setOpen] = useState(false);

  function openGate() {
    onGate?.();
    setOpen(true);
  }

  const openPendingGate = useEffectEvent(openGate);
  useEffect(() => {
    const anchor = anchorRef.current;
    if (!href || !anchor) return;
    anchor.dataset.applyGateReady = "";
    window.__aspirovaApplyGateReady = true;
    if (window.__aspirovaPendingApply === gateId) {
      delete window.__aspirovaPendingApply;
      queueMicrotask(() => openPendingGate());
    }
    return () => { delete anchor.dataset.applyGateReady; };
  }, [gateId, href]);

  function handleClick(event: MouseEvent<HTMLAnchorElement>) {
    if (event.defaultPrevented) {
      // The head script may have caught this click just as React hydrated the link.
      if (window.__aspirovaPendingApply !== gateId) return;
      delete window.__aspirovaPendingApply;
    } else if (resolved && session) {
      onApply?.(session.user.id);
      return;
    }
    event.preventDefault();
    openGate();
  }

  function handleContinue() {
    if (session) onApply?.(session.user.id);
    setOpen(false);
  }

  const link = href ? (
    <a
      ref={anchorRef}
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      className={asButton ? undefined : className}
      data-apply-gate={gateId}
      onClick={handleClick}
      onAuxClick={(event) => { if (event.button === 1) handleClick(event); }}
    >
      {children}
    </a>
  ) : <span className={asButton ? undefined : className}>{children}</span>;

  return (
    <>
      {asButton ? (
        <Button asChild size={size} variant={variant} className={className}>{link}</Button>
      ) : link}
      {href && (
        <Dialog open={open} onOpenChange={setOpen}>
          <DialogContent
            className="max-h-[calc(100dvh-2rem)] grid-rows-[auto_minmax(0,1fr)]"
            onCloseAutoFocus={(event) => {
              if (!anchorRef.current) return;
              event.preventDefault();
              anchorRef.current.focus();
            }}
          >
            <DialogHeader>
              <DialogTitle>{resolved && session ? "You're signed in" : "Sign in to apply"}</DialogTitle>
              <DialogDescription>
                {!resolved ? "Checking your sign-in status…" : session ? continueDescription : description}
              </DialogDescription>
            </DialogHeader>
            {resolved && (session ? (
              <Button asChild>
                <a href={href} target="_blank" rel="noopener noreferrer" onClick={handleContinue}
                  onAuxClick={(event) => { if (event.button === 1) handleContinue(); }}>
                  Continue
                </a>
              </Button>
            ) : (
              <div className="min-h-0 overflow-y-auto">
                {open && <LazyAuthWidget />}
                {open && signInExtra}
              </div>
            ))}
          </DialogContent>
        </Dialog>
      )}
    </>
  );
}
