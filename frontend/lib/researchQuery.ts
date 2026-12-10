import {
  appendCurrentProgrammeFilters,
  parseParamValues,
  parseProgrammesRequest,
  PROGRAMME_FILTER_PARAM_KEYS,
  type ProgrammeSearchParams,
} from "@/lib/programmesQuery";

export const RESEARCH_LIMIT = 100;

// The research-shaped subset of the programmes registry. This page used to
// query only research_internship + fellowship, which rendered 25 of the 82
// active programmes - the other 57 were reachable only at /programmes, so the
// tab looked empty while the content already existed.
//
// scholarship, open_source, recurring_competition and conference stay out on
// purpose: they live in the registry but they are not research.
type ResearchCategory =
  | "research_internship"
  | "fellowship"
  | "international_research"
  | "corporate_research"
  | "government_internship";

export const RESEARCH_CATEGORIES: Array<{ label: string; value: ResearchCategory }> = [
  { label: "Research internships", value: "research_internship" },
  { label: "Fellowships", value: "fellowship" },
  { label: "International research", value: "international_research" },
  { label: "Corporate research", value: "corporate_research" },
  { label: "Government internships", value: "government_internship" },
];
export const RESEARCH_CATEGORY_VALUES = RESEARCH_CATEGORIES.map((category) => category.value);

export function parseSelectedResearchCategories(
  query: ProgrammeSearchParams,
): ResearchCategory[] {
  return parseParamValues(query.category).filter((category): category is ResearchCategory =>
    RESEARCH_CATEGORY_VALUES.includes(category as ResearchCategory),
  );
}

export function researchCategoryHref(query: ProgrammeSearchParams, category?: ResearchCategory): string {
  const search = new URLSearchParams();
  appendCurrentProgrammeFilters(search, query, "category");
  if (category) search.set("category", category);
  const queryString = search.toString();
  return queryString ? `/research?${queryString}` : "/research";
}

export function parseResearchQuery(search: URLSearchParams): ProgrammeSearchParams {
  return Object.fromEntries(
    [...PROGRAMME_FILTER_PARAM_KEYS, "q", "page"].map(key => [key, search.getAll(key)]),
  );
}

export function parseResearchRequest(query: ProgrammeSearchParams) {
  return parseProgrammesRequest(query, {
    allowedCategories: RESEARCH_CATEGORY_VALUES,
    defaultCategories: RESEARCH_CATEGORY_VALUES,
  });
}

export const DEFAULT_RESEARCH_REQUEST = parseResearchRequest({});
