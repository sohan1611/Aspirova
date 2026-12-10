"use client";
import dynamic from "next/dynamic";
import { ELIGIBILITY_FILTER_KEYS } from "@/lib/eligibility";

import { ArrowUpDown, GraduationCap } from "lucide-react";
import { useSearchParams } from "next/navigation";
import { useEffect, useState } from "react";
import { ROLE_FILTER_KEYS, ROLE_OPTIONS } from "@/lib/roleSignalQuery";
import ListingSearchInput from "@/components/ListingSearchInput";
import {
  activeSingleValue,
  activeValues,
  CountedAdvancedFilterShell,
  type CountedFacetsStatus,
  type SearchParamReader,
} from "@/components/CountedAdvancedFilterShell";
import { useFeedNavigation } from "@/components/FeedNavigation";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { getFacets, type FeedParams } from "@/lib/api";
import {
  applyOpportunityListingLocation,
  defaultOpportunityListingLocationOptions,
  getOpportunityListingLocation,
  opportunityListingHref,
  OPPORTUNITY_EXPERIENCE_OPTIONS,
  type OpportunityListingCountedFilters,
  type OpportunityListingLocation,
  type OpportunityListingPath,
  type OpportunityListingSort,
} from "@/lib/opportunityListingQuery";
import type { Facets } from "@/lib/types";
import { cn } from "@/lib/utils";
import { parseSortParams, writeSortParams, type UiSort } from "@/lib/sortParams";

const OpportunityListingAdvancedPanel = dynamic(() => import("./OpportunityListingAdvancedPanel"), {
  loading: () => <p role="status" className="p-4 text-sm text-muted-foreground">Loading filters...</p>,
});

export type OpportunityListingFacetsStatus = CountedFacetsStatus;

export interface OpportunityListingFacetsData extends OpportunityListingCountedFilters {
  facets: Facets;
}

export interface OpportunityListingFacetsState {
  data: OpportunityListingFacetsData | null;
  facetsStatus: OpportunityListingFacetsStatus;
}

const SOURCE_FILTER_OPTIONS = [
  { value: "direct", label: "Direct" },
  { value: "unstop", label: "Unstop" },
  { value: "remoteok", label: "RemoteOK" },
  { value: "devpost", label: "Devpost" },
] as const;
const SORT_OPTIONS: Array<{ value: UiSort; label: string }> = [
  { value: "newest", label: "Newest" },
  { value: "deadline", label: "Closing soon" },
  { value: "pay", label: "Highest paid" },
];
const FACET_CATEGORY_VALUES = new Set(["internship", "job", "hackathon", "competition"]);

const listingFacetsCache = new Map<string, OpportunityListingFacetsData>();
const listingFacetsPromises = new Map<string, Promise<OpportunityListingFacetsData>>();

function cacheKeyFor(baseQuery: FeedParams): string {
  const params = new URLSearchParams();
  if (baseQuery.category) params.set("category", baseQuery.category);
  if (baseQuery.kind) params.set("kind", baseQuery.kind);
  if (baseQuery.remote !== undefined) params.set("remote", String(baseQuery.remote));
  return params.toString();
}

function emptyFacets(): Facets {
  return { companies: [], locations: [], company_counts: [], location_counts: [] };
}

function getFacetRequest(baseQuery: FeedParams) {
  return {
    category:
      baseQuery.category && FACET_CATEGORY_VALUES.has(baseQuery.category)
        ? baseQuery.category
        : undefined,
    kind: baseQuery.kind,
  };
}

function loadOpportunityListingFacetsOnce(
  baseQuery: FeedParams,
): Promise<OpportunityListingFacetsData> {
  const key = cacheKeyFor(baseQuery);
  const cached = listingFacetsCache.get(key);
  if (cached) return Promise.resolve(cached);

  const existing = listingFacetsPromises.get(key);
  if (existing) return existing;

  const promise = Promise.all([
    getFacets(getFacetRequest(baseQuery)),
    import("@/lib/opportunityListingCounts").then(({ loadOpportunityListingControlCounts }) => loadOpportunityListingControlCounts(baseQuery)),
  ]).then(([facets, counts]) => {
    const data = { facets, ...counts };
    listingFacetsCache.set(key, data);
    return data;
  });
  listingFacetsPromises.set(key, promise);
  return promise;
}

export function useOpportunityListingFacets(
  baseQuery: FeedParams,
  enabled = false,
): OpportunityListingFacetsState {
  const key = cacheKeyFor(baseQuery);
  const cached = listingFacetsCache.get(key) ?? null;
  const [data, setData] = useState<OpportunityListingFacetsData | null>(cached);
  const [facetsStatus, setFacetsStatus] =
    useState<OpportunityListingFacetsStatus>(cached ? "loaded" : "loading");

  useEffect(() => {
    if (!enabled || listingFacetsCache.has(key)) return;

    let cancelled = false;
    void loadOpportunityListingFacetsOnce(baseQuery)
      .then((nextData) => {
        if (!cancelled) {
          setData(nextData);
          setFacetsStatus("loaded");
        }
      })
      .catch(() => {
        if (!cancelled) {
          setData({
            facets: emptyFacets(),
            locationOptions: defaultOpportunityListingLocationOptions(baseQuery),
            sourceOptions: SOURCE_FILTER_OPTIONS.map((option) => ({
              ...option,
              count: undefined,
            })),
            experienceOptions: OPPORTUNITY_EXPERIENCE_OPTIONS.map((option) => ({
              ...option,
              count: undefined,
            })),
          });
          setFacetsStatus("error");
        }
      });

    return () => {
      cancelled = true;
    };
  }, [baseQuery, key, enabled]);

  return { data: cached ?? data, facetsStatus: cached ? "loaded" : facetsStatus };
}

export function opportunitySourceOptions(data: OpportunityListingFacetsData | null) {
  if (data?.sourceOptions.length) return data.sourceOptions;
  return SOURCE_FILTER_OPTIONS.map((option) => ({ ...option, count: undefined }));
}

export function opportunityExperienceOptions(data: OpportunityListingFacetsData | null) {
  if (data?.experienceOptions.length) return data.experienceOptions;
  return OPPORTUNITY_EXPERIENCE_OPTIONS.map((option) => ({ ...option, count: undefined }));
}

export function getOpportunityListingAdvancedFilterCount(
  searchParams: SearchParamReader,
): number {
  return (
    activeValues(searchParams, "company").length +
    (activeSingleValue(searchParams, "source") ? 1 : 0) +
    (activeSingleValue(searchParams, "experience") ? 1 : 0) +
    ELIGIBILITY_FILTER_KEYS.filter((key) => activeSingleValue(searchParams, key)).length +
    ROLE_FILTER_KEYS.filter((key) => activeSingleValue(searchParams, key)).length
  );
}

export function OpportunityListingAdvancedFilters({
  basePath,
  data,
  facetsStatus,
  onRequestFacets,
}: {
  basePath: OpportunityListingPath;
  data: OpportunityListingFacetsData | null;
  facetsStatus: OpportunityListingFacetsStatus;
  onRequestFacets: () => void;
}) {
  const searchParams = useSearchParams();
  const { isFeedPending: isPending } = useFeedNavigation();
  const activeFilterCount = getOpportunityListingAdvancedFilterCount(searchParams);

  return (
    <CountedAdvancedFilterShell
      activeFilterCount={activeFilterCount}
      activeFilterLabel="opportunity filters"
      isPending={isPending}
      panelLabel="Opportunity filters"
      mobileDescription="Counted opportunity filters"
      idPrefixBase="opportunity-filter"
      onOpenChange={(open) => { if (open) onRequestFacets(); }}
    >
      {({ idPrefix, onClose }) => (
        <OpportunityListingAdvancedPanel
          basePath={basePath}
          data={data}
          facetsStatus={facetsStatus}
          isPending={isPending}
          idPrefix={idPrefix}
          hasActiveFilters={activeFilterCount > 0}
          sources={opportunitySourceOptions(data)}
          experiences={opportunityExperienceOptions(data)}
          onClose={onClose}
        />
      )}
    </CountedAdvancedFilterShell>
  );
}

export function OpportunityListingFilterBar({
  basePath,
  baseQuery,
  data,
  facetsStatus,
  onRequestFacets,
}: {
  basePath: OpportunityListingPath;
  baseQuery: FeedParams;
  defaultSort: OpportunityListingSort;
  data: OpportunityListingFacetsData | null;
  facetsStatus: OpportunityListingFacetsStatus;
  onRequestFacets: () => void;
}) {
  const searchParams = useSearchParams();
  const query = new URLSearchParams(searchParams.toString());
  const { navigate, isFeedPending: isPending } = useFeedNavigation();
  const activeLocation = getOpportunityListingLocation(query, baseQuery);
  const { uiSort, forStudents } = parseSortParams(searchParams);
  const locationOptions =
    data?.locationOptions ?? defaultOpportunityListingLocationOptions(baseQuery);

  function commit(params: URLSearchParams) {
    params.delete("page");
    navigate(opportunityListingHref(basePath, params));
  }

  function setLocation(location: OpportunityListingLocation) {
    const params = new URLSearchParams(searchParams.toString());
    applyOpportunityListingLocation(params, location, baseQuery);
    commit(params);
  }

  function setSort(nextSort: UiSort, nextForStudents: boolean) {
    const params = new URLSearchParams(searchParams.toString());
    writeSortParams(params, nextSort, nextForStudents);
    commit(params);
  }

  return (
    <div
      aria-busy={isPending}
      className={cn(
        "flex min-w-0 flex-wrap items-center justify-end gap-x-4 gap-y-2",
        isPending && "pointer-events-none cursor-progress",
      )}
    >
      {isPending && (
        <span className="sr-only" role="status">
          Updating opportunities...
        </span>
      )}

      <ListingSearchInput
        path={basePath}
        placeholder="Search opportunities..."
        ariaLabel="Search opportunities"
      />

      <OpportunityListingAdvancedFilters
        basePath={basePath}
        data={data}
        facetsStatus={facetsStatus}
        onRequestFacets={onRequestFacets}
      />

      <div
        className="flex min-w-0 flex-wrap items-center justify-end gap-2"
        role="group"
        aria-label="Filter opportunities by location"
      >
        <span className="eyebrow mr-1">Location</span>
        {locationOptions.map((option) => {
          const isActive = option.value === activeLocation;

          return (
            <Badge
              key={option.value}
              asChild
              variant="outline"
              className={cn("min-h-11 rounded-full px-3 py-1.5 sm:min-h-9", isActive ? "border-primary bg-primary text-primary-foreground" : "bg-card hover:bg-secondary")}
            >
              <button
                type="button"
                aria-pressed={isActive}
                disabled={isPending}
                onClick={() => setLocation(option.value as OpportunityListingLocation)}
                className="gap-1.5 disabled:cursor-wait"
              >
                <span>{option.label}</span>

              </button>
            </Badge>
          );
        })}
      </div>

      <Button
        type="button"
        size="sm"
        variant="outline"
        aria-pressed={forStudents}
        title="Internships and early-career roles first"
        disabled={isPending}
        onClick={() => setSort(uiSort, !forStudents)}
        className={cn(
          forStudents && "border-primary bg-accent text-accent-foreground hover:bg-accent",
        )}
      >
        <GraduationCap aria-hidden="true" />
        For students
      </Button>

      <Select
        value={uiSort}
        disabled={isPending}
        onValueChange={(value) => setSort(value as UiSort, forStudents)}
      >
        <SelectTrigger size="sm" aria-label="Sort opportunities">
          <ArrowUpDown aria-hidden="true" />
          <SelectValue>
            {SORT_OPTIONS.find((option) => option.value === uiSort)?.label}
          </SelectValue>
        </SelectTrigger>
        <SelectContent align="end">
          {SORT_OPTIONS.map((option) => (
            <SelectItem key={option.value} value={option.value}>
              {option.label}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </div>
  );
}

export function OpportunityListingRoleChips({ basePath }: { basePath: OpportunityListingPath }) {
  const searchParams = useSearchParams();
  const { navigate, isFeedPending } = useFeedNavigation();
  if (basePath !== "/jobs" && basePath !== "/internships") return null;
  const selected = searchParams.get("role");

  function toggleRole(value: string) {
    const params = new URLSearchParams(searchParams.toString());
    if (selected === value) params.delete("role");
    else params.set("role", value);
    params.delete("page");
    navigate(opportunityListingHref(basePath, params));
  }

  return (
    <div className="mb-5 w-full min-w-0 max-w-full overflow-x-auto pb-1" role="group" aria-label="Filter by role">
      <div className="flex w-max gap-2">
        {ROLE_OPTIONS.map((option) => (
          <Badge key={option.value} asChild variant="outline" className={cn("rounded-full", selected === option.value ? "border-primary bg-primary text-primary-foreground" : "bg-card hover:bg-secondary")}>
            <button
              type="button"
              aria-pressed={selected === option.value}
              disabled={isFeedPending}
              onClick={() => toggleRole(option.value)}
              className="min-h-11 shrink-0 whitespace-nowrap px-3 py-2 sm:min-h-9"
            >
              {option.label}
            </button>
          </Badge>
        ))}
      </div>
    </div>
  );
}
