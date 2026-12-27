import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import CollectionVisit from "@/components/CollectionVisit";
import FeedGrid from "@/components/FeedGrid";
import { FeedNavigationProvider } from "@/components/FeedNavigation";
import { ListingUnavailable } from "@/components/ListingFeedback";
import { ResearchGrid } from "@/components/ResearchListing";
import ShareButton from "@/components/ShareButton";
import { isIndexableBrowsePage } from "@/lib/browse";
import { COLLECTIONS, COLLECTION_INDEX, collectionPath, collectionSeeAll, loadCollection } from "@/lib/collections";
import { COLLECTION_SLUGS, isCollectionSlug } from "@/lib/collectionSlugs";
import { opportunityCardData } from "@/lib/opportunityCardData";
import { programmeCardData } from "@/lib/programmeCardData";

export const revalidate = 21600;
export const dynamicParams = false;

type Props = { params: Promise<{ slug: string }> };
export function generateStaticParams() {
  return COLLECTION_SLUGS.map(slug => ({ slug }));
}

export async function generateMetadata({ params }: Props): Promise<Metadata> {
  const { slug } = await params;
  if (!isCollectionSlug(slug)) notFound();
  const { title, description } = COLLECTIONS[slug];
  const path = collectionPath(slug);
  const { data } = await loadCollection(slug);
  return {
    title,
    description,
    alternates: { canonical: path },
    robots: { index: isIndexableBrowsePage(data?.total), follow: true },
    openGraph: { type: "website", url: path, title, description, images: ["/opengraph-image"] },
    twitter: { card: "summary_large_image", title, description, images: ["/opengraph-image"] },
  };
}

export default async function CollectionPage({ params }: Props) {
  const { slug } = await params;
  if (!isCollectionSlug(slug)) notFound();
  const config = COLLECTIONS[slug];
  const results = await loadCollection(slug);
  const date = results.data?.loadedAt;
  const refreshed = date ? new Intl.DateTimeFormat("en-GB", { dateStyle: "long", timeZone: "UTC" }).format(date) : null;
  const seeAll = collectionSeeAll(config);
  return (
    <main className="mx-auto w-full max-w-[1680px] px-4 py-10 sm:px-6 sm:py-14 lg:px-10 xl:px-12">
      <CollectionVisit slug={slug} />
      <header className="max-w-3xl">
        <h1 className="font-serif text-4xl font-bold leading-tight tracking-tight sm:text-5xl">{config.title}</h1>
        <p className="mt-4 max-w-2xl text-sm leading-6 text-muted-foreground sm:text-base sm:leading-7">
          {config.description + (refreshed ? " Last refreshed on " + refreshed + "." : " The last refresh time is unavailable.")}
        </p>
      </header>
      <div className="mb-5 mt-8 flex flex-wrap items-center gap-2 border-b border-border pb-4">
        <ShareButton slug={slug} path={collectionPath(slug)} title={config.title} />
        <Link href={seeAll} className="ml-auto text-sm underline underline-offset-4">See all</Link>
      </div>
      {results.type === "feed" && results.data ? (
        <FeedNavigationProvider>
          <FeedGrid items={results.data.items.map(opportunityCardData)} cols={3}
            skeletonCount={results.data.items.length} emptyTitle="No open listings here yet."
            emptyHref={seeAll.split("?")[0]} emptyQuery={seeAll.split("?")[1]}
            emptyActionLabel="See all" collectionOrigin={slug} />
        </FeedNavigationProvider>
      ) : results.type === "programmes" && results.data ? (
        <ResearchGrid data={{ ...results.data, items: results.data.items.map(programmeCardData) }} />
      ) : <ListingUnavailable />}
      <nav aria-label="Related collections" className="mt-10 border-t border-border pt-5">
        <h2 className="font-serif text-xl font-bold">Related collections</h2>
        <ul className="mt-3 flex flex-wrap gap-4 text-sm">
          {COLLECTION_INDEX.filter(collection => collection.slug !== slug).map(collection =>
            <li key={collection.slug}><Link className="underline underline-offset-4" href={collectionPath(collection.slug)}>{collection.title}</Link></li>)}
        </ul>
      </nav>
    </main>
  );
}
