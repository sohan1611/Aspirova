"use client";

import dynamic from "next/dynamic";

import Link from "next/link";
import { ListingFailure, ListingSnapshotNotice } from "@/components/ListingFeedback";
import { useState } from "react";
import { useSearchParams } from "next/navigation";
import FeedCountryPreference from "@/components/FeedCountryPreference";
import { hasSavedSearchParams, savedSearchParamsFromQuery } from "@/lib/savedSearchParams";
import FeedGrid from "@/components/FeedGrid";
import ListingResultsState, { listingEmptyDescription } from "@/components/ListingResultsState";
import { FeedNavigationProvider } from "@/components/FeedNavigation";
import {
  OpportunityListingFilterBar,
  OpportunityListingRoleChips,
  useOpportunityListingFacets,
} from "@/components/OpportunityListingFilters";
import { Button } from "@/components/ui/button";
import type { FeedParams } from "@/lib/api";
import { resolveFeedOrder } from "@/lib/feedOrder";
import { useFeedPreference } from "@/lib/feedPreference";
import type { FeedResultData } from "@/lib/feedQuery";
import { useListingResults } from "@/lib/listingResults";
import { ROLE_FILTER_KEYS } from "@/lib/roleSignalQuery";
import {
  loadOpportunityListingData,
  opportunityCountLabel,
  opportunityListingPageHref,
  parseOpportunityListingRequest,
  type OpportunityListingPath,
  type OpportunityListingSort,
} from "@/lib/opportunityListingQuery";

const OpportunityListingActiveFilterChips = dynamic(() => import("./OpportunityListingActiveFilterChips"));
const EmailMatchesButton = dynamic(() => import("@/components/EmailMatchesButton"));
const SearchBestMatches = dynamic(() => import("@/components/SearchBestMatches"));
const CHIP_PARAMS = ["q", "scope", "country", "remote", "company", "source", "experience", "visa", "sort", ...ROLE_FILTER_KEYS];

interface OpportunityLandingResultsProps {
  initialData: FeedResultData | null;
  basePath: OpportunityListingPath;
  baseQuery: FeedParams;
  initialPage: number;
  limit: number;
  defaultSort: OpportunityListingSort;
}

export default function OpportunityLandingResults({
  initialData,
  basePath,
  baseQuery,
  initialPage,
  limit,
  defaultSort,
}: OpportunityLandingResultsProps) {
  const searchParams = useSearchParams();
  const query = new URLSearchParams(searchParams.toString());
  const request = parseOpportunityListingRequest(query, {
    basePath,
    baseQuery,
    defaultSort,
    initialPage,
    limit,
  });
  const [facetsRequested, setFacetsRequested] = useState(false);
  const { data: facetsData, facetsStatus } = useOpportunityListingFacets(baseQuery, facetsRequested);
  const { countryCode, preferredCountry, hydrated } = useFeedPreference();
  const preferenceApplies =
    (request.canReusePrerendered || ["/jobs", "/internships", "/remote"].includes(basePath)) &&
    !request.q &&
    !request.filters.scope &&
    !request.filters.country &&
    !query.has("scope") &&
    !query.has("country") &&
    request.sort !== "deadline";
  const preference = preferenceApplies ? preferredCountry : null;
  const order = resolveFeedOrder(preference, hydrated);
  const prefer_country = order.prefer_country ?? (request.canReusePrerendered && preferenceApplies ? null : undefined);
  const queryKey = JSON.stringify([query.toString(), request.page, prefer_country]);

  // Results are held outside React, keyed by the query string - see
  // lib/listingResults.ts for why component state could not hold them on these
  // statically prerendered, useSearchParams-reading routes.
  const { settled, retry } = useListingResults(
    basePath,
    queryKey,
    !request.canReusePrerendered || order.shouldRefetch,
    () => loadOpportunityListingData({ ...request, prefer_country }),
    initialData,
    request.q,
    hydrated,
  );

  // A preference-only fetch keeps the prerendered list visible while it settles.
  const isLoading = !request.canReusePrerendered && (!settled || settled.status === "loading");
  const data = settled?.data ?? initialData;
  if (!data) return <ListingFailure retry={retry} pending={settled?.status === "loading"} />;
  const totalPages = Math.max(1, Math.ceil(data.total / request.limit));

  return (
    <FeedNavigationProvider>
      <div className="mb-5 mt-10 flex flex-wrap items-center justify-between gap-4 border-b border-border pb-4">
        <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-2">
          <p className="eyebrow">Open opportunities</p>
          <p className="tnum text-sm text-muted-foreground">
            {!isLoading && !settled?.error ? (opportunityCountLabel(data.total, data.open_total)) : (data.items.length ? "Previously loaded opportunities" : settled?.status === "failed" ? "Results unavailable" : "Loading opportunities")}
            {preferenceApplies && (
              <FeedCountryPreference countryCode={countryCode} preferredCountry={preference} />
            )}
          </p>
        </div>

        {["/internships", "/jobs", "/remote"].includes(basePath) && hasSavedSearchParams(query) && (
          <EmailMatchesButton params={savedSearchParamsFromQuery({ ...request.filters, q: request.q })} />
        )}
        <OpportunityListingFilterBar
          basePath={basePath}
          baseQuery={baseQuery}
          defaultSort={defaultSort}
          data={facetsData}
          facetsStatus={facetsStatus}
          onRequestFacets={() => setFacetsRequested(true)}
        />
      </div>

      {CHIP_PARAMS.some(key => query.has(key)) && (
        <OpportunityListingActiveFilterChips basePath={basePath} baseQuery={baseQuery} data={facetsData} />
      )}

      <OpportunityListingRoleChips basePath={basePath} />

      {request.q?.trim() && <SearchBestMatches scope={basePath} queryKey={queryKey} q={request.q} loading={isLoading || Boolean(settled?.error)} />}

      {data.loadedAt && !settled?.error && <ListingSnapshotNotice loadedAt={data.loadedAt} expiresAt={data.expiresAt} />}
      <ListingResultsState
        loadedAt={settled?.loadedAt ?? data.loadedAt}
        loading={isLoading}
        error={settled?.error ?? null}
        retry={retry}
        retrying={settled?.retrying ?? false}
        hasItems={data.items.length > 0}
        skeletonCount={data.items.length || Math.min(request.limit, 9)}
        cols={3}
      >
        <FeedGrid
          emptyQuery={query.toString()}
          suggestion={data.total === 0 ? data.suggestion : undefined}
          emptyFacets={facetsData?.facets}
          items={data.items}
          reserveRows={basePath === "/jobs" || basePath === "/internships"}
          cols={3}
          skeletonCount={data.items.length || Math.min(request.limit, 9)}
          emptyHref={basePath}
          emptyActionLabel="Clear filters"
          emptyTitle="Nothing open here - yet."
          emptyDescription={listingEmptyDescription(
            query,
            "Aspirova is always discovering more from public sources. Try a broader search or clear your filters.",
          )}
        />
      </ListingResultsState>

      {!isLoading && !settled?.error && totalPages > 1 && (
        <nav
          className="mt-8 flex flex-wrap items-center justify-center gap-3 sm:gap-4"
          aria-label="Opportunities pagination"
        >
          <Button
            variant="outline"
            size="sm"
            disabled={request.page <= 1}
            asChild={request.page > 1}
          >
            {request.page > 1 ? (
              <Link href={opportunityListingPageHref(basePath, query, request, request.page - 1)} rel="prev">
                Previous
              </Link>
            ) : (
              "Previous"
            )}
          </Button>
          <span className="tnum text-sm text-muted-foreground">
            Page {request.page} of {totalPages}
          </span>
          <Button
            variant="outline"
            size="sm"
            disabled={request.page >= totalPages}
            asChild={request.page < totalPages}
          >
            {request.page < totalPages ? (
              <Link href={opportunityListingPageHref(basePath, query, request, request.page + 1)} rel="next">
                Next
              </Link>
            ) : (
              "Next"
            )}
          </Button>
        </nav>
      )}
    </FeedNavigationProvider>
  );
}
