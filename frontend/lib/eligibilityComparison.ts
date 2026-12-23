import type { AccountMe, EligibilityDetails, EligibilityFacts, EligibilityMode } from "./types";

export const MODE_LABELS: Record<EligibilityMode, string> = {
  show: "Show everything",
  hide_conflicts: "Hide stated conflicts",
  stated_only: "Only stated matches",
};

export const DEGREE_OPTIONS = [
  { value: "diploma", label: "Diploma" },
  { value: "bachelor", label: "Bachelor’s (including B.Tech)" },
  { value: "master", label: "Master’s" },
  { value: "doctorate", label: "Doctorate" },
] as const;

export const CLEARED_DETAILS = {
  stage: null, degree: null, work_authorization: null,
  preferred_locations: null, eligibility_mode: null,
} satisfies EligibilityDetails;

export type ReaderDetails = EligibilityDetails & {
  college: string | null;
  graduation_year: number | null;
  country?: string | null;
};

export function hasComparisonDetails(details: ReaderDetails | null | undefined): boolean {
  return Boolean(details && (details.college || details.graduation_year || details.stage || details.degree ||
    details.work_authorization?.length));
}

export function readerDetails(account: AccountMe): ReaderDetails | null {
  const profile = account.field_profile;
  const details: ReaderDetails = {
    college: account.college,
    graduation_year: account.graduation_year,
    stage: profile?.stage,
    degree: profile?.degree,
    work_authorization: profile?.work_authorization,
    preferred_locations: profile?.preferred_locations,
    eligibility_mode: profile?.eligibility_mode,
  };
  if (hasComparisonDetails(details)) return { ...details, country: profile?.country };
  return details.preferred_locations?.length ? details : null;
}

// Keep in step with regions_for_country in core/eligibility_facts.py.
const REGIONS = {
  EUROPE: "AL AD AT BY BE BA BG HR CY CZ DK EE FI FR DE GR HU IS IE IT XK LV LI LT LU MT MD MC ME NL MK NO PL PT RO RU SM RS SK SI ES SE CH UA GB VA",
  ASIA: "AF AM AZ BH BD BT BN KH CN CY GE IN ID IR IQ IL JP JO KZ KW KG LA LB MY MV MN MM NP KP OM PK PS PH QA SA SG KR LK SY TW TJ TH TL TR TM AE UZ VN YE HK MO",
  APAC: "AF AM AZ BD BT BN KH CN GE IN ID JP KZ KG LA MY MV MN MM NP KP PK PH SG KR LK TW TJ TH TL TM UZ VN HK MO AU NZ FJ PG SB VU WS TO FM KI MH PW NR TV",
  NORTH_AMERICA: "US CA MX",
  LATAM: "AR BO BR CL CO CR CU DO EC SV GT HT HN MX NI PA PY PE PR UY VE BZ GF GY SR",
  MIDDLE_EAST: "BH IR IQ IL JO KW LB OM PS QA SA SY TR AE YE",
  AFRICA: "DZ AO BJ BW BF BI CV CM CF TD KM CG CD CI DJ EG GQ ER SZ ET GA GM GH GN GW KE LS LR LY MG MW ML MR MU MA MZ NA NE NG RW ST SN SC SL SO ZA SS SD TZ TG TN UG ZM ZW",
};

function regionsForCountry(country: string): string[] {
  const code = country.toUpperCase();
  const regions = [code, "WORLDWIDE", ...Object.entries(REGIONS).filter(([, codes]) =>
    codes.split(" ").includes(code)).map(([region]) => region)];
  if (regions.some(region => ["EUROPE", "MIDDLE_EAST", "AFRICA"].includes(region))) regions.push("EMEA");
  return regions;
}

function campusKey(value: string): string {
  return value.toLowerCase().replace(/,/g, " ").trim().replace(/\s+/g, " ")
    .replace(/^indian institute of technology /, "iit ")
    .replace(/^national institute of technology /, "nit ")
    .replace(/^birla institute of technology and science /, "bits ");
}

// Mirrors student_requirements in core/eligibility_facts.py.
const ACCEPTED_DEGREES = {
  diploma: ["diploma"],
  bachelor: ["bachelor"],
  master: ["master", "bachelor"],
  doctorate: ["doctorate", "master", "bachelor"],
};

export function prefersLocation(location: string | null | undefined, preferred: string[] | null | undefined): boolean {
  if (!location) return false;
  const stored = location.toLowerCase();
  return preferred?.slice(0, 10).some(place => {
    const term = place.trim().slice(0, 80).toLowerCase();
    return Boolean(term && stored.includes(term));
  }) ?? false;
}

type MatchState = "match" | "conflict" | "unknown";

export function compareEligibility(facts: EligibilityFacts | null | undefined, details: ReaderDetails) {
  const rules = [
    ["grad_years", "Graduation year", "Listing names other graduation years", details.graduation_year ? [details.graduation_year] : []],
    ["stages", "Study level", "Listing names other study levels", details.stage ? [details.stage] : []],
    ["degree_levels", "Degree", "Listing names other degrees", details.degree ? ACCEPTED_DEGREES[details.degree] ?? [] : []],
    ["campuses", "Campus", "Listing names other campuses", details.college ? [campusKey(details.college)] : []],
    ["remote_regions", "Remote region", "Listing limits remote work to other regions", details.country ? regionsForCountry(details.country) : []],
    ["work_authorization", "Work authorization", "Listing asks for authorization in other countries", details.work_authorization ?? []],
  ] as const;
  const dimensions = rules.map(([key, label, conflict, requested]) => {
    const fact = facts?.[key];
    const values = fact?.value;
    let state: MatchState = "unknown";
    let reason = fact?.evidence ? "Listing gives no comparable " + label.toLowerCase() : label + " not stated";
    if (values?.length) {
      reason = "Add your " + label.toLowerCase() + " to compare";
      if (requested.length) {
        state = values.some(value => (requested as readonly (string | number)[]).includes(
          key === "campuses" ? campusKey(String(value)) : value,
        )) ? "match" : "conflict";
        reason = state === "conflict" ? conflict : key === "grad_years"
          ? "Open to " + String(requested[0]) + " graduates"
          : key === "stages" && requested[0] === "undergraduate"
            ? "Open to undergraduates" : label + " matches your details";
      }
    }
    return { key, label, state, reason, quote: fact?.evidence ?? null };
  });
  const decisive = dimensions.find(item => item.state === "conflict") ?? dimensions.find(item => item.state === "match");
  const hasStatement = dimensions.some(item => item.quote);
  return {
    dimensions,
    state: decisive?.state ?? "unknown",
    reason: decisive?.reason ?? (hasStatement ? "Match unknown from your details" : "Eligibility not stated"),
  };
}
