import type { User } from "@supabase/supabase-js";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { clearDeletedAccountStorage, tokenIssuedAt } from "@/lib/accountDeletion";
import { AccountDeletionError, deleteAccount } from "@/lib/api";
import { createClient } from "@/lib/supabase/client";
import { toast } from "@/lib/toast";

const REAUTH_KEY = "aspirova:deletion-reauth";

function forgetPendingReauth() {
  try { sessionStorage.removeItem(REAUTH_KEY); } catch { /* Storage unavailable. */ }
}

/**
 * The state and steps of deleting an account. Call it where the settings section
 * mounts, not where the dialog opens: a deletion that was waiting for a fresh
 * sign-in resumes on mount.
 */
export function useAccountDeletion(user: User | null | undefined, accessToken: string) {
  const supabase = createClient();
  const router = useRouter();
  const [open, setOpen] = useState(false);
  const [confirmation, setConfirmation] = useState("");
  const [deletionError, setDeletionError] = useState<string | null>(null);
  const [reauthRequired, setReauthRequired] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const deleteInFlight = useRef(false);
  const resumedReauth = useRef(false);

  const handleDelete = useCallback(async (token: string) => {
    if (deleteInFlight.current) return;
    deleteInFlight.current = true;
    setDeleting(true);
    setDeletionError(null);
    try {
      await deleteAccount(token);
    } catch (error) {
      if (error instanceof AccountDeletionError && error.detail === "active_subscription") {
        setDeletionError("Cancel your subscription under Subscription first so it will not renew. Then return here to delete your account.");
      } else if (error instanceof AccountDeletionError && error.detail === "reauth_required") {
        setReauthRequired(true);
        // OAuth leaves this page. Resume only this confirmed request, for this
        // same account, within ten minutes. No email or credentials are stored.
        try {
          sessionStorage.setItem(REAUTH_KEY, JSON.stringify({ userId: user?.id, at: Date.now(), issuedAt: tokenIssuedAt(token) }));
        } catch { /* Inline password sign-in still works without storage. */ }
      } else {
        setDeletionError("We couldn't confirm account deletion. Check your connection and try again.");
      }
      deleteInFlight.current = false;
      setDeleting(false);
      return;
    }
    let signedOut = false;
    try {
      const { error } = await supabase.auth.signOut({ scope: "local" });
      signedOut = !error;
    } catch { /* The identity may already be gone. Clear local data anyway. */ }
    clearDeletedAccountStorage(user?.id);
    if (!signedOut) {
      // A full navigation also discards the client's in-memory session when
      // revocation was unreachable. The destination displays the success toast.
      window.location.replace("/?account=deleted");
      return;
    }
    toast.success("Your account has been deleted.");
    router.replace("/");
    router.refresh();
  }, [router, supabase, user, setDeletionError, setReauthRequired, setDeleting]);

  useEffect(() => {
    if (resumedReauth.current) return;
    try {
      const raw = sessionStorage.getItem(REAUTH_KEY);
      if (!raw) return;
      const pending = JSON.parse(raw);
      if (pending.userId !== user?.id || typeof pending.at !== "number" || typeof pending.issuedAt !== "number" || Date.now() - pending.at < 0 || Date.now() - pending.at > 600_000) {
        sessionStorage.removeItem(REAUTH_KEY);
        return;
      }
      const issuedAt = tokenIssuedAt(accessToken);
      if (issuedAt === null || issuedAt <= pending.issuedAt) return;
      resumedReauth.current = true;
      sessionStorage.removeItem(REAUTH_KEY);
      void Promise.resolve().then(() => {
        setOpen(true);
        setConfirmation("DELETE");
        return handleDelete(accessToken);
      });
    } catch { /* A missing or invalid pending request cannot trigger deletion. */ }
  }, [accessToken, handleDelete, user?.id]);

  function handleOpenChange(nextOpen: boolean) {
    if (deleting) return;
    setOpen(nextOpen);
    if (!nextOpen) {
      setConfirmation("");
      setReauthRequired(false);
      setDeletionError(null);
      forgetPendingReauth();
    }
  }

  function handleReauthenticated(token: string) {
    forgetPendingReauth();
    setReauthRequired(false);
    void handleDelete(token);
  }

  return {
    open,
    handleOpenChange,
    confirmation,
    setConfirmation,
    deletionError,
    reauthRequired,
    deleting,
    handleDelete,
    handleReauthenticated,
  };
}
