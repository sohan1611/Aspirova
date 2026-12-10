import { Suspense } from "react";
import type { Metadata } from "next";
import { ListingUnavailable } from "@/components/ListingFeedback";
import ResearchResults from "@/components/ResearchResults";
import { ResearchCategoryLinks, ResearchGrid, ResearchResultsHeading } from "@/components/ResearchListing";
import { getFacets } from "@/lib/api";
import { withBuildFallback } from "@/lib/buildFallback";
import { programmeCardData } from "@/lib/programmeCardData";
import { loadProgrammes } from "@/lib/programmesQuery";
import { DEFAULT_RESEARCH_REQUEST, RESEARCH_CATEGORY_VALUES, RESEARCH_LIMIT } from "@/lib/researchQuery";

export const revalidate = 21600;

const TITLE = "Research fellowships & internships";
const DESCRIPTION =
  "Explore India's flagship IISc, IIT, NIT and TIFR research internships and fellowships, auto-curated with links to the official source.";

export const metadata: Metadata = {
  title: TITLE,
  description: DESCRIPTION,
  alternates: { canonical: "/research" },
  openGraph: {
    title: TITLE,
    description: DESCRIPTION,
    type: "website",
    url: "/research",
  },
};

export default async function ResearchPage() {
  const [{ data }, facets] = await Promise.all([
    withBuildFallback(() => loadProgrammes(DEFAULT_RESEARCH_REQUEST, RESEARCH_LIMIT), result => result.items.length),
    getFacets({ source: "programmes", category: RESEARCH_CATEGORY_VALUES }, revalidate).catch(() => null),
  ]);
  const programmeFacets = facets && {
    companies: [],
    locations: [],
    programme_categories: facets.programme_categories,
    programme_fields: facets.programme_fields,
    programme_organisers: facets.programme_organisers,
    programme_institution_types: facets.programme_institution_types,
    programme_statuses: facets.programme_statuses,
  };
  // Reuse the same compact payload in the static fallback and hydrated default.
  const grid = data ? <ResearchGrid data={{
    items: data.items.map(programmeCardData),
    loadedAt: data.loadedAt,
    expiresAt: data.expiresAt,
  }} /> : <ListingUnavailable />;

  return (
    <main className="mx-auto w-full max-w-[1680px] px-4 py-10 sm:px-6 sm:py-14 lg:px-10 xl:px-12">
      <header className="max-w-3xl">
        <p className="eyebrow">The research track</p>
        <h1 className="mt-3 font-serif text-4xl font-bold leading-tight tracking-tight text-foreground sm:text-5xl">
          Research fellowships & internships
        </h1>
        <p className="mt-4 max-w-2xl text-sm leading-6 text-muted-foreground sm:text-base sm:leading-7">
          Explore India&apos;s flagship institute-run research programmes from IISc, the IITs,
          NITs, TIFR and the national science academies. These recurring programmes are
          shown with the windows they usually open in; students must confirm the live cycle
          on the official page.
        </p>
      </header>

      <Suspense fallback={<>
        <ResearchCategoryLinks query={{}} />
        <ResearchResultsHeading total={data?.total ?? null} />
        {grid}
      </>}>
        <ResearchResults initialTotal={data?.total ?? null} facets={programmeFacets}>
          {grid}
        </ResearchResults>
      </Suspense>
    </main>
  );
}
