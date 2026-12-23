import type { Metadata } from "next";
import { Suspense } from "react";
import { ListingSnapshotNotice, ListingUnavailable } from "@/components/ListingFeedback";
import FeedCountryPreference from "@/components/FeedCountryPreference";
import FeedGrid from "@/components/FeedGrid";
import { FeedNavigationProvider } from "@/components/FeedNavigation";
import FeedResults from "@/components/FeedResults";
import MostViewed from "@/components/MostViewed";
import RecentlyViewed from "@/components/RecentlyViewed";
import HomeActionDesk from "@/components/HomeDesk";
import HomePreviews from "@/components/HomePreviews";
import SignedOutHeroVisibility from "@/components/SignedOutHeroVisibility";
import SignedOutHero from "@/components/SignedOutHero";
import StatsBar from "@/components/StatsBar";
import TopCompanies from "@/components/TopCompanies";
import { withBuildFallback } from "@/lib/buildFallback";
import { getFeed, getStats, getTrending } from "@/lib/api";
import { fetchCalendar, parseCalendarParams, todayIST } from "@/lib/hiringCalendar";
import { type FeedResultData, defaultFeedRequest, loadFeedData } from "@/lib/feedQuery";
import { SERVER_DEFAULT_COUNTRY } from "@/lib/feedOrder";
import { feedCardData } from "@/lib/opportunityCardData";
import type { StatsResponse } from "@/lib/types";

// Keep this page on ISR by leaving `searchParams` to the client. Reading them
// here would force a full server render on every visit.
// Filtered and search URLs are handled by FeedResults after hydration.
// Literal, not an imported constant, because Next only honours a statically
// analysable value here.
export const revalidate = 21600;
export const metadata: Metadata = { alternates: { canonical: "/" } };

// Every fetch below passes the page's own window. A fetch revalidate lower than
// the page's silently caps the route's ISR window, so leaving getStats at its 300s
// default would have quietly reduced this page to a 5-minute cache.
const PAGE_REVALIDATE = 21600;

async function loadStats(signal?: AbortSignal): Promise<StatsResponse | null> {
  return getStats(PAGE_REVALIDATE, signal);
}

// Prerendered into the static HTML as the Suspense fallback below. FeedResults
// calls useSearchParams, which in a static route pushes its whole subtree to the
// client - so without this fallback the listings would vanish from the HTML that
// crawlers see. None of the components here call useSearchParams, so this renders
// on the server. It is the default feed, which is what a bare "/" should show.
function DefaultFeed({
  data,
  mostViewed,
  cols,
}: {
  data: FeedResultData | null;
  mostViewed: React.ReactNode;
  cols: number;
}) {
  if (!data) return <ListingUnavailable />;
  return (
    <>
      <div id="feed-search" className="min-h-36 scroll-mt-20 sm:min-h-28" />
      <FeedNavigationProvider>
        <div className="mb-3 flex flex-wrap items-center justify-between gap-3 pt-10">
          <p className="min-h-10 text-sm text-muted-foreground">
            {typeof data.open_total === "number"
              ? `${data.open_total.toLocaleString("en-IN")} open jobs and internships`
              : `${data.total.toLocaleString("en-IN")} opportunities`}
            <FeedCountryPreference countryCode={SERVER_DEFAULT_COUNTRY} preferredCountry={SERVER_DEFAULT_COUNTRY} />
          </p>
        </div>
        {data.loadedAt && <ListingSnapshotNotice loadedAt={data.loadedAt} expiresAt={data.expiresAt} />}
        <FeedGrid
          items={data.items}
          cols={cols}
          reserveRows
          skeletonCount={data.items.length || 9}
        />
        <TopCompanies />
        {mostViewed}
      </FeedNavigationProvider>
    </>
  );
}

export default async function HomePage() {
  const request = defaultFeedRequest();

  const calendarQuery = parseCalendarParams(new URLSearchParams(), todayIST());
  const asOf = Date.parse(`${calendarQuery.from}T00:00:00+05:30`);
  // IST midnight can fall inside a six-hour cache bucket. Refresh the closing
  // snapshot when its cutoff changes, before filtering out yesterday's dates.
  // Run reads concurrently. Each withBuildFallback has a 40s hosted build
  // budget, leaving room under Next's 60s page limit for the recovery shell
  // to render. A failed/null feed is retried on client mount and by ISR.
  const [stats, trending, feed, closing, calendar] = await Promise.all([
    withBuildFallback(loadStats, data => data?.opportunities ?? 0).then(state => state.data),
    withBuildFallback(signal => getTrending(undefined, PAGE_REVALIDATE, true, signal), data => data.items.length).then(state => state.data),
    withBuildFallback(signal => loadFeedData(request, PAGE_REVALIDATE, signal), data => data.items.length).then(state => state.data),
    withBuildFallback(signal => getFeed({ sort: "deadline", deadline_confidence: "explicit", limit: 6 }, PAGE_REVALIDATE, signal, `closing:${asOf}`), data => data.items.length).then(state => state.data),
    withBuildFallback(signal => fetchCalendar(calendarQuery, { signal }, PAGE_REVALIDATE), data => data.items.length).then(state => state.data),
  ]);
  const data = feedCardData(feed);
  const mostViewed = <MostViewed items={trending?.items ?? []} />;

  return (
    <main className="mx-auto max-w-[1680px] px-4 pb-10 sm:px-6 lg:px-10 xl:px-12">
      <SignedOutHero />
      <HomeActionDesk />
      {stats && <StatsBar stats={stats} />}
      <RecentlyViewed />

      <section aria-labelledby="home-feed-title" className="pt-6">
        <h2 id="home-feed-title" className="font-serif text-2xl font-bold">Explore all opportunities</h2>
        <Suspense
          fallback={
            <DefaultFeed data={data} mostViewed={mostViewed} cols={request.cols} />
          }
        >
          <FeedResults initialData={data} mostViewed={mostViewed} />
        </Suspense>
      </section>
      <SignedOutHeroVisibility>
        <div className="auth-collapse-while-pending mt-8">
          <HomePreviews closing={closing?.items ?? null} calendar={calendar?.items ?? null} asOf={asOf} />
        </div>
      </SignedOutHeroVisibility>
    </main>
  );
}
