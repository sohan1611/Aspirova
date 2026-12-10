"use client";

import { useSearchParams } from "next/navigation";
import { activeSingleValue, activeValues, optionLabel, setRepeatedParam } from "@/components/CountedAdvancedFilterShell";
import { ActiveFilterChips, type ActiveFilterChip } from "@/components/CountedFilterControls";
import { useFeedNavigation } from "@/components/FeedNavigation";
import { opportunitySourceOptions, opportunityExperienceOptions, type OpportunityListingFacetsData } from "@/components/OpportunityListingFilters";
import type { FeedParams } from "@/lib/api";
import {
  applyOpportunityListingLocation,
  clearOpportunityListingFilters,
  defaultOpportunityListingLocationOptions,
  getOpportunityListingLocation,
  opportunityListingHref,
  type OpportunityListingPath,
} from "@/lib/opportunityListingQuery";
import { ROLE_FILTER_KEYS, roleFilterLabel } from "@/lib/roleSignalQuery";
import { parseSortParams } from "@/lib/sortParams";

export default function OpportunityListingActiveFilterChips({
  basePath,
  baseQuery,
  data,
}: {
  basePath: OpportunityListingPath;
  baseQuery: FeedParams;
  data: OpportunityListingFacetsData | null;
}) {
  const searchParams = useSearchParams();
  const query = new URLSearchParams(searchParams.toString());
  const { navigate, isFeedPending: isPending } = useFeedNavigation();
  const locationOptions =
    data?.locationOptions ?? defaultOpportunityListingLocationOptions(baseQuery);

  function commit(params: URLSearchParams) {
    params.delete("page");
    navigate(opportunityListingHref(basePath, params));
  }

  function removeSingleParam(key: string) {
    const params = new URLSearchParams(searchParams.toString());
    params.delete(key);
    commit(params);
  }

  function removeCompany(value: string) {
    const params = new URLSearchParams(searchParams.toString());
    const nextValues = activeValues(searchParams, "company").filter(
      (currentValue) => currentValue !== value,
    );
    setRepeatedParam(params, "company", nextValues);
    commit(params);
  }

  function removeLocation() {
    const params = new URLSearchParams(searchParams.toString());
    applyOpportunityListingLocation(params, "all", baseQuery);
    commit(params);
  }

  function clearAllFilters() {
    const params = new URLSearchParams(searchParams.toString());
    clearOpportunityListingFilters(params);
    commit(params);
  }

  const filters: ActiveFilterChip[] = [];
  const { uiSort } = parseSortParams(searchParams);
  if (uiSort !== "newest") {
    const label = uiSort === "deadline" ? "Closing soon" : "Highest paid";
    filters.push({ id: "sort", label, humanLabel: label, onRemove: () => removeSingleParam("sort") });
  }
  const q = activeSingleValue(searchParams, "q");
  if (q) {
    filters.push({
      id: "q",
      label: `Search: "${q}"`,
      humanLabel: `Search: "${q}"`,
      onRemove: () => removeSingleParam("q"),
    });
  }

  const location = getOpportunityListingLocation(query, baseQuery);
  const hasLocationFilter =
    activeSingleValue(searchParams, "scope") ||
    activeSingleValue(searchParams, "country") ||
    (activeSingleValue(searchParams, "remote") &&
      activeSingleValue(searchParams, "remote") !== String(baseQuery.remote));
  if (hasLocationFilter) {
    const label =
      activeSingleValue(searchParams, "remote") === "false"
        ? "On-site"
        : optionLabel(locationOptions, location);
    filters.push({
      id: "location",
      label,
      humanLabel: `Location: ${label}`,
      onRemove: removeLocation,
    });
  }

  for (const value of activeValues(searchParams, "company")) {
    const label = optionLabel(data?.facets.company_counts, value);
    filters.push({
      id: `company:${value}`,
      label,
      humanLabel: `Company: ${label}`,
      onRemove: () => removeCompany(value),
    });
  }

  const source = activeSingleValue(searchParams, "source");
  if (source) {
    const label = optionLabel(opportunitySourceOptions(data), source);
    filters.push({
      id: "source",
      label,
      humanLabel: `Source: ${label}`,
      onRemove: () => removeSingleParam("source"),
    });
  }

  const experience = activeSingleValue(searchParams, "experience");
  if (experience) {
    const label = optionLabel(opportunityExperienceOptions(data), experience);
    filters.push({
      id: "experience",
      label,
      humanLabel: `Experience: ${label}`,
      onRemove: () => removeSingleParam("experience"),
    });
  }

  for (const key of ROLE_FILTER_KEYS) {
    const value = activeSingleValue(searchParams, key);
    if (!value) continue;
    const label = roleFilterLabel(key, value);
    filters.push({ id: key, label, humanLabel: label, onRemove: () => removeSingleParam(key) });
  }

  const visa = activeSingleValue(searchParams, "visa");
  if (visa === "needs") {
    filters.push({ id: "visa", label: "I need visa sponsorship", humanLabel: "I need visa sponsorship", onRemove: () => removeSingleParam("visa") });
  }

  const clearableFilterCount =
    (uiSort !== "newest" ? 1 : 0) +
    (hasLocationFilter ? 1 : 0) +
    activeValues(searchParams, "company").length +
    (source ? 1 : 0) +
    (experience ? 1 : 0) +
    (visa === "needs" ? 1 : 0) +
    ROLE_FILTER_KEYS.filter((key) => activeSingleValue(searchParams, key)).length;

  return (
    <ActiveFilterChips
      filters={filters}
      disabled={isPending}
      onClearAll={clearAllFilters}
      showClearAll={clearableFilterCount > 0}
    />
  );
}
