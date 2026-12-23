"use client";

import { Mail, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { getAccount, updateAccount } from "@/lib/api";
import { digestAnswerBy, needsDigestAnswer, rememberDigestAnswered, snoozeDigestQuestion } from "@/lib/digestQuestion";
import { toast } from "@/lib/toast";
import type { AccountMe } from "@/lib/types";

// Let the page settle first: the question is never the reason someone came.
const ASK_DELAY_MS = 2000;

export function DigestQuestionContent({
  account,
  saving,
  onAnswer,
  onLater,
}: {
  account: AccountMe;
  saving: boolean;
  onAnswer: (yes: boolean) => void;
  onLater: () => void;
}) {
  const answerBy = digestAnswerBy(account);
  return (
    <aside
      aria-labelledby="digest-question-title"
      className="fixed inset-x-4 bottom-[calc(5.5rem+env(safe-area-inset-bottom))] z-30 rounded-xl border border-border bg-card p-4 shadow-lg md:inset-x-auto md:bottom-6 md:left-6 md:w-96"
    >
      <div className="flex items-start gap-3">
        <span className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-primary/10 text-primary">
          <Mail className="size-4" aria-hidden="true" />
        </span>
        <div className="min-w-0 flex-1">
          <h2 id="digest-question-title" className="pr-8 text-sm font-semibold text-foreground">
            {answerBy ? "Keep emailing you new opportunities?" : "Email me new opportunities?"}
          </h2>
          <p className="mt-1 text-sm text-muted-foreground">
            {answerBy
              ? `We now ask before sending our digest. Yours will stop after ${answerBy} unless you say yes.`
              : "A short digest of new roles and hackathons, every few days. You can stop it at any time."}
          </p>
          <div className="mt-3 flex flex-wrap gap-2">
            <Button type="button" size="sm" disabled={saving} onClick={() => onAnswer(true)}>
              {answerBy ? "Yes, keep it" : "Yes, email me"}
            </Button>
            <Button type="button" size="sm" variant="outline" disabled={saving} onClick={() => onAnswer(false)}>
              {answerBy ? "No, stop it" : "No thanks"}
            </Button>
          </div>
        </div>
      </div>
      <Button type="button" variant="ghost" size="icon-sm" className="absolute top-2 right-2" aria-label="Ask me later" onClick={onLater}>
        <X aria-hidden="true" />
      </Button>
    </aside>
  );
}

export default function DigestQuestionCard({ userId, accessToken }: { userId: string; accessToken: string }) {
  const [account, setAccount] = useState<AccountMe | null>(null);
  const [saving, setSaving] = useState(false);
  const checked = useRef(false);

  useEffect(() => {
    if (checked.current) return;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      getAccount(accessToken, controller.signal)
        .then((loaded) => {
          checked.current = true;
          if (needsDigestAnswer(loaded)) setAccount(loaded);
          else if (loaded.digest_choice) rememberDigestAnswered(userId);
        })
        .catch(() => {
          // Nobody asked for this request: stay quiet and try on the next page load.
        });
    }, ASK_DELAY_MS);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [accessToken, userId]);

  if (!account) return null;

  async function answer(yes: boolean) {
    setSaving(true);
    try {
      await updateAccount(accessToken, { notification_prefs: { daily_digest: yes } });
      rememberDigestAnswered(userId);
      setAccount(null);
      toast.success(yes ? "You'll get our digest by email." : "We won't email you the digest.");
    } catch {
      toast.error("We couldn't save your answer. Please try again.");
    } finally {
      setSaving(false);
    }
  }

  return (
    <DigestQuestionContent
      account={account}
      saving={saving}
      onAnswer={(yes) => void answer(yes)}
      onLater={() => {
        snoozeDigestQuestion(userId);
        setAccount(null);
      }}
    />
  );
}
