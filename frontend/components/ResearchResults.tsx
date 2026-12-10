"use client";

import { useEffect, useSyncExternalStore, type ReactNode } from "react";
import { useSearchParams } from "next/navigation";
import { FeedNavigationProvider } from "@/components/FeedNavigation";
import { ListingFailure } from "@/components/ListingFeedback";
import { ProgrammesActiveFilterChips } from "@/components/ProgrammesAdvancedFilters";
import ProgrammesListingControls from "@/components/ProgrammesListingControls";
import { ResearchCategoryLinks, ResearchGrid, ResearchResultsHeading } from "@/components/ResearchListing";
import type { ListingSnapshot } from "@/lib/listingFetch";
import { createListingStore } from "@/lib/listingStore";
import { loadProgrammes } from "@/lib/programmesQuery";
import { DEFAULT_RESEARCH_REQUEST, parseResearchQuery, parseResearchRequest, RESEARCH_LIMIT } from "@/lib/researchQuery";
import type { Facets, ProgrammeListResponse } from "@/lib/types";

const PATH = "/research";
const defaultKey = JSON.stringify(DEFAULT_RESEARCH_REQUEST);
const results = createListingStore<ListingSnapshot<ProgrammeListResponse>>();
const serverSnapshot = () => null;

export default function ResearchResults({ initialTotal, facets, children }: {
  initialTotal: number | null;
  facets: Facets | null;
  children: ReactNode;
}) {
  const search = useSearchParams();
  const query = parseResearchQuery(new URLSearchParams(search.toString()));
  const request = parseResearchRequest(query);
  const key = JSON.stringify(request);
  const reusePrerender = initialTotal !== null && key === defaultKey;
  const result = useSyncExternalStore(results.subscribe, () => results.get(key), serverSnapshot);

  useEffect(() => {
    if (!reusePrerender) {
      results.load(PATH, key, () => loadProgrammes(JSON.parse(key), RESEARCH_LIMIT), null);
    }
  }, [key, reusePrerender]);

  const pending = !reusePrerender && (!result || result.status === "loading");
  const data = reusePrerender || (result?.error && !result.data?.items.length) ? null : result?.data;

  return (
    <FeedNavigationProvider>
      <ResearchCategoryLinks query={query} />
      <ResearchResultsHeading total={data?.total ?? (reusePrerender ? initialTotal : null)} unavailable={!reusePrerender && Boolean(result?.error)}>
        <ProgrammesListingControls
          facets={facets}
          facetsStatus={facets ? "loaded" : "error"}
          path={PATH}
          activeFilterLabel="research filters"
          panelLabel="Research filters"
          mobileDescription="Counted research filters"
          searchPlaceholder="Search research..."
          searchLabel="Search research programmes"
        />
      </ResearchResultsHeading>
      <ProgrammesActiveFilterChips facets={facets} path={PATH} />
      {!reusePrerender && result?.error && (
        <ListingFailure
          loadedAt={data?.loadedAt}
          retry={() => results.load(PATH, key, () => loadProgrammes(request, RESEARCH_LIMIT), null, true)}
        />
      )}
      <div aria-busy={pending}>
        {data ? <ResearchGrid data={data} query={search.toString()} facets={facets} /> : (pending || reusePrerender) && children}
      </div>
    </FeedNavigationProvider>
  );
}
