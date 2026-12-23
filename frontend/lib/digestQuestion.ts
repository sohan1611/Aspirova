import type { AccountMe } from "@/lib/types";

// Remembers on this device that the question is settled, so answered readers cost
// no extra account request. The account itself holds the real answer.
const STORAGE_PREFIX = "aspirova:digest-question:";
const ANSWERED = "answered";
export const SNOOZE_MS = 7 * 24 * 60 * 60 * 1000;

// Pages where the question would interrupt, or where the setting is already shown.
const QUIET_PATHS = ["/account", "/reset-password"];

const LONG_DATE = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "long", timeZone: "UTC" });

export function isQuietPath(pathname: string): boolean {
  return QUIET_PATHS.some((path) => pathname === path || pathname.startsWith(`${path}/`));
}

export function mayAskAboutDigest(userId: string, now = Date.now()): boolean {
  try {
    const stored = window.localStorage.getItem(STORAGE_PREFIX + userId);
    if (stored === null) return true;
    return stored !== ANSWERED && !(Number(stored) > now);
  } catch {
    // Without storage a dismissed question would return on every page.
    return false;
  }
}

function remember(userId: string, value: string): void {
  try {
    window.localStorage.setItem(STORAGE_PREFIX + userId, value);
  } catch {
    // The answer is saved on the account; only the shortcut is lost.
  }
}

export function rememberDigestAnswered(userId: string): void {
  remember(userId, ANSWERED);
}

export function snoozeDigestQuestion(userId: string, now = Date.now()): void {
  remember(userId, String(now + SNOOZE_MS));
}

/** An API that does not report the choice yet has nothing to ask about. */
export function needsDigestAnswer(account: AccountMe): boolean {
  return account.digest_choice?.answer === null;
}

export function digestAnswerBy(account: AccountMe): string | null {
  const value = account.digest_choice?.answer_by;
  if (!value) return null;
  const parsed = new Date(`${value}T00:00:00Z`);
  return Number.isNaN(parsed.getTime()) ? null : LONG_DATE.format(parsed);
}
