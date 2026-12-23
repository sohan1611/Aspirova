import { cache } from "react";
import { getFeed, getProgrammes, type FeedParams, type ProgrammeParams } from "./api";
import { BROWSE_LIMIT, BROWSE_REVALIDATE } from "./browse";
import { withBuildFallback } from "./buildFallback";
import { COLLECTION_SLUGS, type CollectionSlug } from "./collectionSlugs";

const ROLE_ORDER = { kind: "roles", prefer_country: "IN", status: "open" } as const;

interface CollectionInfo {
  title: string;
  description: string;
}

type CollectionConfig = CollectionInfo & (
  { type: "feed"; filters: FeedParams } |
  { type: "programmes"; filters: ProgrammeParams }
);

export const COLLECTIONS: Record<CollectionSlug, CollectionConfig> = {
  "summer-2027-internships": {
    title: "Summer 2027 internships",
    description: "Find open internships whose titles explicitly say Summer 2027. Listings in India are shown first.",
    type: "feed",
    filters: { ...ROLE_ORDER, category: "internship", collection_filter: "summer_2027" },
  },
  "paid-remote-student-roles": {
    title: "Paid remote student roles",
    description: "Pay is stated for every remote internship and job here. The jobs name undergraduates or recent graduates.",
    type: "feed",
    filters: { ...ROLE_ORDER, paid: true, remote: true, collection_filter: "paid_remote" },
  },
  "iit-research-internships": {
    title: "IIT research internships",
    description: "Browse research internships hosted by an Indian Institute of Technology. We include editions marked open after verification and keep to the published application window.",
    type: "programmes",
    filters: { category: "research_internship", institution_type: "iit", status: "open" },
  },
  "machine-learning-roles": {
    title: "Machine learning roles",
    description: "Browse internships and jobs whose titles mention machine learning or ML. Listings in India are shown first.",
    type: "feed",
    filters: { ...ROLE_ORDER, collection_filter: "machine_learning" },
  },
  "upcoming-hackathons": {
    title: "Upcoming hackathons",
    description: "Find hackathons with a current registration window or a recent open-registration signal from their platform. Listings in India are shown first.",
    type: "feed",
    filters: { category: "hackathon", kind: "competitions", status: "open", prefer_country: "IN", collection_filter: "open_hackathon" },
  },
};

export const COLLECTION_INDEX = COLLECTION_SLUGS.map(slug => ({ slug, ...COLLECTIONS[slug] }));

export function collectionPath(slug: CollectionSlug) {
  return "/collections/" + slug;
}

export function collectionSeeAll(config: CollectionConfig) {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(config.filters)) {
    for (const item of Array.isArray(value) ? value : [value]) query.append(key, String(item));
  }
  return (config.type === "programmes" ? "/research" : "/") + "?" + query.toString();
}

export const loadCollection = cache(async (slug: CollectionSlug) => {
  const config = COLLECTIONS[slug];
  if (config.type === "programmes") {
    const { data } = await withBuildFallback(() =>
      getProgrammes({ ...config.filters, limit: BROWSE_LIMIT }, BROWSE_REVALIDATE), snapshot => snapshot.items.length);
    return { type: config.type, data };
  }
  const { data } = await withBuildFallback(signal =>
    getFeed({ ...config.filters, limit: BROWSE_LIMIT }, BROWSE_REVALIDATE, signal), snapshot => snapshot.items.length);
  return { type: config.type, data };
});
