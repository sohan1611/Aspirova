import { getFeed, type FeedParams } from "@/lib/api";
import {
  locationDefinitions,
  OPPORTUNITY_EXPERIENCE_OPTIONS,
  OPPORTUNITY_SOURCE_OPTIONS,
  type OpportunityListingCountedFilters,
} from "@/lib/opportunityListingQuery";

async function totalFor(baseQuery: FeedParams, filters: FeedParams): Promise<number> {
  const data = await getFeed({ ...baseQuery, ...filters, page: 1, limit: 1 });
  return data.total;
}

export async function loadOpportunityListingControlCounts(
  baseQuery: FeedParams,
): Promise<OpportunityListingCountedFilters> {
  const locations = locationDefinitions(baseQuery);
  const [locationCounts, sourceCounts, experienceCounts] = await Promise.all([
    Promise.all(locations.map((option) => totalFor(baseQuery, option.params))),
    Promise.all(
      OPPORTUNITY_SOURCE_OPTIONS.map((option) =>
        totalFor(baseQuery, { source: option.value }),
      ),
    ),
    Promise.all(
      OPPORTUNITY_EXPERIENCE_OPTIONS.map((option) =>
        totalFor(baseQuery, { experience: option.value }),
      ),
    ),
  ]);

  return {
    locationOptions: locations.map((option, index) => ({
      value: option.value,
      label: option.label,
      count: locationCounts[index] ?? 0,
    })),
    sourceOptions: OPPORTUNITY_SOURCE_OPTIONS.map((option, index) => ({
      value: option.value,
      label: option.label,
      count: sourceCounts[index] ?? 0,
    })),
    experienceOptions: OPPORTUNITY_EXPERIENCE_OPTIONS.map((option, index) => ({
      value: option.value,
      label: option.label,
      count: experienceCounts[index] ?? 0,
    })),
  };
}
