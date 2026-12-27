"use client";

import dynamic from "next/dynamic";

import Link from "next/link";
import { ListingFailure, ListingSnapshotNotice } from "@/components/ListingFeedback";
import { useSearchParams } from "next/navigation";
import FeedCountryPreference from "@/components/FeedCountryPreference";
import FeedGrid from "@/components/FeedGrid";
import ListingResultsState, { listingEmptyDescription } from "@/components/ListingResultsState";
import { FeedNavigationProvider } from "@/components/FeedNavigation";
import FeedViewControls from "@/components/FeedViewControls";
import ForYouControl from "@/components/ForYouControl";
import PersonalisePrompt from "@/components/PersonalisePrompt";
import SearchFilters from "@/components/SearchFilters";
import TopCompanies from "@/components/TopCompanies";
import { Button } from "@/components/ui/button";
import { resolveFeedOrder } from "@/lib/feedOrder";
import { useFeedPreference } from "@/lib/feedPreference";
import { findExternalCompany } from "@/lib/externalCompanies";
import { type FeedResultData, loadFeedData, parseFeedRequest } from "@/lib/feedQuery";
import { useListingResults } from "@/lib/listingResults";
import { matchesResearchIntent } from "@/lib/programmes";
import type { ReactNode } from "react";
import { useEligibilityAccount } from "@/lib/useEligibilityAccount";
import MatchesMode from "@/components/MatchesMode";
import { hasComparisonDetails } from "@/lib/eligibilityComparison";

const SearchBestMatches = dynamic(() => import("@/components/SearchBestMatches"));
const SourceCompanyCard = dynamic(() => import("@/components/SourceCompanyCard"));

interface FeedResultsProps {
  // The statically prerendered clean default feed. Reused as-is whenever the
  // visitor's query string describes that same view, which is the overwhelming
  // majority of traffic - that reuse is the entire point of this component.
  initialData: FeedResultData | null;
  mostViewed: ReactNode;
}

function pageHref(searchParams: URLSearchParams, page: number): string {
  const next = new URLSearchParams(searchParams.toString());
  next.set("page", String(page));
  return `/?${next.toString()}`;
}

export default function FeedResults({ initialData, mostViewed }: FeedResultsProps) {
  const searchParams = useSearchParams();
  // During the static prerender useSearchParams() yields an empty set, which
  // parses to exactly the default request - so the build renders initialData and
  // the HTML ships with real listings in it.
  const query = new URLSearchParams(searchParams.toString());
  const request = parseFeedRequest(query);
  const { account, session, resolved, accessToken } = useEligibilityAccount();
  const privateMatches = request.isForYou && !request.q && Boolean(accessToken);
  const details = request.isForYou && !request.q ? account?.details : null;
  const mode = details?.eligibility_mode ?? "show";

  const { countryCode, preferredCountry, hydrated } = useFeedPreference();
  const preferenceApplies =
    !request.q &&
    !request.filters.prefer_country &&
    !request.isForYou &&
    !query.has("scope") &&
    !query.has("country") &&
    request.sort !== "deadline";
  const preference = preferenceApplies ? preferredCountry : null;
  const { shouldRefetch, prefer_country } = resolveFeedOrder(preference, hydrated);
  const queryKey = JSON.stringify([query.toString(), prefer_country]);

  // Results are held outside React, keyed by route plus query string - see
  // lib/listingResults.ts for why component state could not hold them on these
  // statically prerendered, useSearchParams-reading routes.
  const { settled, retry } = useListingResults(
    privateMatches ? "/matches/" + session?.user.id + "/" + (account?.revision ?? 0) : "/",
    queryKey,
    !request.canReusePrerenderedFeed || shouldRefetch,
    () => loadFeedData({ ...request, prefer_country }, undefined, undefined, privateMatches ? accessToken : undefined),
    privateMatches ? null : initialData,
    request.q,
    hydrated && (!request.isForYou || resolved),
  );

  // A preference-only fetch keeps the prerendered list visible while it settles.
  const isLoading = !request.canReusePrerenderedFeed && (!settled || settled.status === "loading");
  const data = settled?.data ?? initialData;
  const modeControl = details && hasComparisonDetails(details) && accessToken && <MatchesMode mode={mode} accessToken={accessToken} />;

  const sourceCompany = request.q ? findExternalCompany(request.q) : undefined;
  const showResearch = request.q ? matchesResearchIntent(request.q) : false;
  if (!data) return <>{modeControl}<ListingFailure retry={retry} pending={settled?.status === "loading"} /></>;
  const totalPages = Math.max(1, Math.ceil(data.total / request.limit));

  return (
    <>
      <FeedNavigationProvider>
        <div id="feed-search" className="mb-5 scroll-mt-20 pt-5 sm:pt-8">
          <PersonalisePrompt />
          <ForYouControl />
          <div className="mt-3">
            <SearchFilters />
          </div>
        </div>

        {modeControl}
        <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
          <p className="min-h-10 text-sm text-muted-foreground">
            {!isLoading && !settled?.error ? (!request.q && !request.isForYou && typeof data.open_total === "number"
              ? `${data.open_total.toLocaleString("en-IN")} ${request.kind === "roles" ? "open jobs and internships" : "open opportunities"}`
              : `${data.total.toLocaleString("en-IN")} opportunities`) : (data.items.length ? "Previously loaded opportunities" : settled?.status === "failed" ? "Results unavailable" : "Loading opportunities")}
            {preferenceApplies && (
              <FeedCountryPreference countryCode={countryCode} preferredCountry={preference} />
            )}
          </p>
          <FeedViewControls cols={request.cols} rows={request.rows} />
        </div>

        {sourceCompany && (
          <section className="mb-6 max-w-md">
            <p className="eyebrow mb-3">Straight to source</p>
            <SourceCompanyCard company={sourceCompany} />
          </section>
        )}

        {showResearch && (
          <section className="mb-6 max-w-md">
            <div className="rounded-lg border border-border bg-card p-5 shadow-soft">
              <p className="eyebrow">Research track</p>
              <p className="mt-3 text-sm leading-6 text-muted-foreground">
                India&apos;s flagship IISc, IIT, NIT &amp; TIFR research fellowships and
                internships, with the windows they usually open in.
              </p>
              <Button asChild variant="outline" size="sm" className="mt-4">
                <Link href="/research">Explore the research track →</Link>
              </Button>
            </div>
          </section>
        )}

        {request.q?.trim() && <SearchBestMatches scope="/" queryKey={queryKey} q={request.q} loading={isLoading || Boolean(settled?.error)} excludeCompanyNames={sourceCompany ? [sourceCompany.name] : undefined} />}

        {data.loadedAt && !settled?.error && <ListingSnapshotNotice loadedAt={data.loadedAt} expiresAt={data.expiresAt} />}
        <ListingResultsState
          loadedAt={settled?.loadedAt ?? data.loadedAt}
          loading={isLoading}
          error={settled?.error ?? null}
          retry={retry}
          retrying={settled?.retrying ?? false}
          hasItems={data.items.length > 0}
          skeletonCount={data.items.length || Math.min(request.limit, 9)}
          cols={request.cols}
        >
          <FeedGrid
            emptyQuery={query.toString()}
            suggestion={data.total === 0 ? data.suggestion : undefined}
            items={data.items}
            eligibilityDetails={details}
            reserveRows
            cols={request.cols}
            skeletonCount={data.items.length || Math.min(request.limit, 9)}
            emptyHref="/"
            emptyActionLabel="Clear filters"
            emptyDescription={listingEmptyDescription(
              query,
              "Try a broader search or clear your filters.",
            )}
          />
        </ListingResultsState>

        {!isLoading && !settled?.error && totalPages > 1 && (
          <div className="mt-8 flex flex-wrap items-center justify-center gap-3 sm:gap-4">
            <Button
              variant="outline"
              size="sm"
              disabled={request.page <= 1}
              asChild={request.page > 1}
            >
              {request.page > 1 ? (
                <Link href={pageHref(query, request.page - 1)}>Previous</Link>
              ) : (
                "Previous"
              )}
            </Button>
            <span className="text-sm text-muted-foreground">
              Page {request.page} of {totalPages}
            </span>
            <Button
              variant="outline"
              size="sm"
              disabled={request.page >= totalPages}
              asChild={request.page < totalPages}
            >
              {request.page < totalPages ? (
                <Link href={pageHref(query, request.page + 1)}>Next</Link>
              ) : (
                "Next"
              )}
            </Button>
          </div>
        )}
        <TopCompanies />
        {request.isCleanDefaultFeed && mostViewed}
      </FeedNavigationProvider>
    </>
  );
}
