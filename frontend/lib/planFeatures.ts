// Show only features that run today; plan flags stay so features can return by adding their line back.
export const FEATURE_LABELS: Array<[string, (value: unknown) => string | null]> = [
  [
    "dream_companies_limit",
    (value) =>
      typeof value === "number"
        ? `Follow ${value} ${value === 1 ? "company" : "companies"}`
        : value === null
          ? "Follow unlimited companies"
          : null,
  ],
  ["daily_digest", (value) => (value === true ? "Opportunity digest email" : null)],
  [
    "instant_alerts",
    (value) =>
      value === true
        ? "Company alerts after each daily crawl that finds a matching role"
        : "Up to one company-alert email a day",
  ],
  ["weekly_report", (value) => (value === true ? "Weekly career report" : null)],
];
