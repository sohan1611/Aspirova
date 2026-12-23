import type { AccountMe } from "@/lib/types";

export const NOTIFICATION_KEYS = ["weekly_report", "instant_alerts", "daily_digest", "closing_soon", "career_reminders"] as const;
export const ALWAYS_AVAILABLE_NOTIFICATION_KEYS = new Set<string>(["instant_alerts", "closing_soon", "daily_digest", "career_reminders"]);
/** Off until the reader turns them on; every other email is on until turned off. */
const OPT_IN_NOTIFICATION_KEYS = new Set<string>(["career_reminders"]);

export function isNotificationLocked(key: (typeof NOTIFICATION_KEYS)[number], account: AccountMe): boolean {
  return !ALWAYS_AVAILABLE_NOTIFICATION_KEYS.has(key)
    && account.plan?.features != null
    && account.plan.features[key] !== true;
}

export function isNotificationEnabled(key: (typeof NOTIFICATION_KEYS)[number], account: AccountMe): boolean {
  if (isNotificationLocked(key, account)) return false;
  const answer = account.notification_prefs?.[key];
  if (typeof answer === "boolean") return answer;
  // The digest needs a yes; until one is given the API says whether it is still sent.
  if (key === "daily_digest") return account.digest_choice?.receiving ?? true;
  return !OPT_IN_NOTIFICATION_KEYS.has(key);
}

export function countEnabledNotifications(account: AccountMe): number {
  return NOTIFICATION_KEYS.filter((key) => isNotificationEnabled(key, account)).length;
}
