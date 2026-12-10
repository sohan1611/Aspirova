import Link from "next/link";
import BrowseLinks from "@/components/BrowseLinks";
import OpportunityLandingPage from "@/components/OpportunityLandingPage";
import { ListingSnapshotNotice } from "@/components/ListingFeedback";
import EmailMatchesButton from "@/components/EmailMatchesButton";
import { savedSearchParamsFromQuery } from "@/lib/savedSearchParams";
import { opportunityCardData } from "@/lib/opportunityCardData";
import FeedGrid from "@/components/FeedGrid";
import { FeedNavigationProvider } from "@/components/FeedNavigation";
import {
  BROWSE_LIMIT,
  loadBrowsePage,
  type BrowseConfig,
} from "@/lib/browse";

export default async function BrowsePage({ config }: { config: BrowseConfig }) {
  const data = await loadBrowsePage(config);
  if (!data) return <OpportunityLandingPage initialData={null} title={config.title} intro={config.description} basePath={config.category === "internship" ? "/internships" : "/jobs"} query={config.query} page={1} limit={BROWSE_LIMIT} />;
  return (
    <main className="mx-auto w-full max-w-[1680px] px-4 py-10 sm:px-6 sm:py-14 lg:px-10 xl:px-12">
      <header className="max-w-3xl">
        <p className="eyebrow">Open opportunities</p>
        <h1 className="mt-3 font-serif text-4xl font-bold leading-tight tracking-tight text-foreground sm:text-5xl">
          {config.title}
        </h1>
        <p className="mt-4 max-w-2xl text-sm leading-6 text-muted-foreground sm:text-base sm:leading-7">
          {config.description}
        </p>
      </header>
      <FeedNavigationProvider>
        <div className="mb-5 mt-10 flex flex-wrap items-center justify-between gap-3 border-b border-border pb-4">
          <p className="tnum text-sm text-muted-foreground">{data.total.toLocaleString("en-IN")} open</p>
          <EmailMatchesButton params={savedSearchParamsFromQuery(config.query)} />
        </div>
        <ListingSnapshotNotice loadedAt={data.loadedAt} expiresAt={data.expiresAt} />
        <FeedGrid
          items={data.items.map(opportunityCardData)}
          cols={3}
          skeletonCount={data.items.length}
          emptyHref={config.category === "internship" ? "/internships" : "/jobs"}
          emptyQuery={config.seeAll.split("?")[1] ?? ""}
          emptyActionLabel="See all"
          emptyTitle="No open listings here yet."
          emptyDescription="Check the original sources or browse other listings."
        />
      </FeedNavigationProvider>
      {data.total > BROWSE_LIMIT && (
        <Link className="mt-8 inline-block text-sm underline underline-offset-4" href={config.seeAll}>
          See all
        </Link>
      )}
      <BrowseLinks category={config.category} />
    </main>
  );
}
