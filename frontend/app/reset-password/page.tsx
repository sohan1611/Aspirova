"use client";

import { AlertCircle, CheckCircle2, KeyRound, Loader2 } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState, type ReactNode } from "react";
import HeaderAuth from "@/components/HeaderAuth";
import { PasswordInput } from "@/components/PasswordInput";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
} from "@/components/ui/card";
import { Label } from "@/components/ui/label";
import { passwordUpdateErrorMessage } from "@/lib/authErrors";
import { forgetRecovery, prepareApplyContinuation } from "@/lib/applyReturn";
import { MIN_PASSWORD_LENGTH } from "@/lib/password";
import { createClient } from "@/lib/supabase/client";
import { useSessionState } from "@/lib/useSession";

function Shell({ children }: { children: ReactNode }) {
  return (
    <main className="mx-auto w-full max-w-5xl px-4 py-10">
      <Card className="mx-auto max-w-md">{children}</Card>
    </main>
  );
}

export default function ResetPasswordPage() {
  const { session, resolved, recovery } = useSessionState();
  const router = useRouter();
  const supabase = createClient();
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [updatedUserId, setUpdatedUserId] = useState<string>();
  const verified = !!(recovery?.verified && session && recovery.userId === session.user.id);

  async function handleSubmit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!verified || !session) return;
    setError(null);

    if (password.length < MIN_PASSWORD_LENGTH) {
      setError(`Password must be at least ${MIN_PASSWORD_LENGTH} characters.`);
      return;
    }
    if (password !== confirmPassword) {
      setError("Those passwords do not match.");
      return;
    }

    setSaving(true);
    try {
      const { error: updateError } = await supabase.auth.updateUser({ password });
      if (updateError) {
        setError(passwordUpdateErrorMessage(updateError, "reset"));
        return;
      }
      forgetRecovery();
      setUpdatedUserId(session.user.id);
    } catch (caught) {
      setError(passwordUpdateErrorMessage(caught, "reset"));
    } finally {
      setSaving(false);
    }
  }

  // The reset link carries a PKCE code that has to be exchanged before a
  // session exists. Showing "expired" during that exchange would tell the user
  // their working link is broken, so wait for a settled answer first.
  if (!resolved) {
    return (
      <Shell>
        <CardContent
          className="flex items-center justify-center gap-3 py-10"
          role="status"
          aria-label="Checking your reset link"
        >
          <Loader2 className="size-5 animate-spin text-primary" aria-hidden="true" />
          <h1 className="text-sm font-normal text-muted-foreground">
            Checking your reset link…
          </h1>
        </CardContent>
      </Shell>
    );
  }

  if (verified && updatedUserId === session?.user.id) {
    return (
      <Shell>
        <CardHeader>
          <CheckCircle2 className="size-9 text-primary" aria-hidden="true" />
          <h1 className="font-serif text-2xl font-semibold">Password updated</h1>
          <CardDescription>
            You&apos;re signed in with your new password on this device.
          </CardDescription>
        </CardHeader>
        <CardFooter>
          <Button onClick={() => {
            if (recovery?.target && updatedUserId) {
              prepareApplyContinuation(recovery.target, updatedUserId);
              router.push(recovery.target);
            } else router.push("/");
          }}>{recovery?.target ? "Return to listing" : "Go to Aspirova"}</Button>
        </CardFooter>
      </Shell>
    );
  }

  if (!verified || !session) {
    return (
      <Shell>
        <CardHeader>
          <AlertCircle className="size-9 text-destructive" aria-hidden="true" />
          <h1 className="font-serif text-2xl font-semibold">
            This reset link is invalid or has expired
          </h1>
          <CardDescription>
            Reset links can only be used once, and they stop working after a
            while. Request a new one from the sign-in form.
          </CardDescription>
        </CardHeader>
        <CardFooter>
          {recovery?.target ? <Button onClick={() => router.push(recovery.target!)}>Return to listing</Button> : <HeaderAuth triggerLabel="Sign in" />}
        </CardFooter>
      </Shell>
    );
  }

  return (
    <Shell>
      <CardHeader>
        <KeyRound className="size-9 text-primary" aria-hidden="true" />
        <h1 className="font-serif text-2xl font-semibold">Choose a new password</h1>
        <CardDescription>
          {`Setting a new password for ${session.user.email ?? "your account"}.`}
        </CardDescription>
      </CardHeader>
      <CardContent>
        <form onSubmit={handleSubmit} noValidate className="grid gap-4">
          <div className="grid gap-1.5">
            <Label htmlFor="reset-password">New password</Label>
            <PasswordInput
              id="reset-password"
              minLength={MIN_PASSWORD_LENGTH}
              autoComplete="new-password"
              value={password}
              onChange={(event) => setPassword(event.target.value)}
            />
            <p className="text-sm text-muted-foreground">
              {`Use at least ${MIN_PASSWORD_LENGTH} characters.`}
            </p>
          </div>

          <div className="grid gap-1.5">
            <Label htmlFor="reset-password-confirm">Confirm new password</Label>
            <PasswordInput
              id="reset-password-confirm"
              minLength={MIN_PASSWORD_LENGTH}
              autoComplete="new-password"
              value={confirmPassword}
              onChange={(event) => setConfirmPassword(event.target.value)}
            />
          </div>

          {error && (
            <p role="alert" className="text-sm text-destructive">
              {error}
            </p>
          )}

          <div>
            <Button type="submit" disabled={saving || !password || !confirmPassword}>
              {saving && <Loader2 className="animate-spin" aria-hidden="true" />}
              {saving ? "Updating…" : "Update password"}
            </Button>
          </div>
        </form>
      </CardContent>
    </Shell>
  );
}
