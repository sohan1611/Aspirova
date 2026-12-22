"use client";

import type { User } from "@supabase/supabase-js";
import { Loader2, Trash2 } from "lucide-react";
import Link from "next/link";
import AuthWidget from "@/components/AuthWidget";
import { useAccountDeletion } from "@/components/account/useAccountDeletion";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

/** The delete button and its dialog. Render it with the section, so a pending deletion can resume. */
export default function DeleteAccountDialog({
  user,
  accessToken,
}: {
  user: User | null | undefined;
  accessToken: string;
}) {
  const {
    open,
    handleOpenChange,
    confirmation,
    setConfirmation,
    deletionError,
    reauthRequired,
    deleting,
    handleDelete,
    handleReauthenticated,
  } = useAccountDeletion(user, accessToken);

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogTrigger asChild>
        <Button variant="destructive-ghost">
          <Trash2 aria-hidden="true" />Delete account
        </Button>
      </DialogTrigger>
      <DialogContent className="max-h-[90dvh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>Delete your account permanently?</DialogTitle>
          <DialogDescription>
            This deletes your profile, saved and tracked listings, saved searches, followed companies, watched programmes, notifications, resume file and embedding, and bug reports. Account access is disabled immediately. Failed file or identity cleanup is retried. This cannot be undone. Billing records required by law are kept. Routine encrypted backups rotate after 7 days for daily backups and 4 weeks for weekly backups. Your deleted data can remain in those backups until they rotate out. The one-off migration archive taken on 2 November 2026 will be permanently deleted on 1 February 2027. See our{" "}
            <Link href="/privacy" className="font-medium text-foreground underline underline-offset-4">Privacy Policy</Link>.
          </DialogDescription>
        </DialogHeader>
        <div className="grid gap-2">
          <Label htmlFor="delete-confirmation">Type DELETE</Label>
          <Input id="delete-confirmation" autoComplete="off" value={confirmation} disabled={deleting} onChange={(event) => setConfirmation(event.target.value)} />
        </div>
        {deletionError && <div role="alert" className="grid gap-2 text-sm text-destructive">
          <p>{deletionError}</p>
          {deletionError.startsWith("Cancel your subscription") && <Link href="/account?section=subscription" className="underline">Go to Subscription</Link>}
        </div>}
        {reauthRequired && <div className="grid gap-3">
          <p className="text-sm">Sign in again to confirm it is you. Deletion will retry after you sign in.</p>
          <AuthWidget reauthenticate expectedUserId={user?.id} onAuthenticated={handleReauthenticated} />
        </div>}
        <DialogFooter>
          <DialogClose asChild>
            <Button variant="outline" disabled={deleting}>Cancel</Button>
          </DialogClose>
          <Button variant="destructive" disabled={confirmation !== "DELETE" || deleting || reauthRequired} onClick={() => void handleDelete(accessToken)}>
            {deleting && <Loader2 className="animate-spin" aria-hidden="true" />}
            {deleting ? "Deleting…" : "Delete my account"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
