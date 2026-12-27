export const COLLECTION_SLUGS = [
  "summer-2027-internships",
  "paid-remote-student-roles",
  "iit-research-internships",
  "machine-learning-roles",
  "upcoming-hackathons",
] as const;

export type CollectionSlug = typeof COLLECTION_SLUGS[number];

export function isCollectionSlug(value: string | null): value is CollectionSlug {
  return COLLECTION_SLUGS.some(slug => slug === value);
}

const COLLECTION_ORIGIN_KEY = "aspirova:collection-origin";

export function rememberCollectionOrigin(listing: string, collection: CollectionSlug) {
  try {
    window.sessionStorage.setItem(COLLECTION_ORIGIN_KEY, JSON.stringify({ listing, collection }));
  } catch {
    // Storage can be unavailable. Navigation still works.
  }
}

export function takeCollectionOrigin(listing: string): CollectionSlug | undefined {
  try {
    const stored = window.sessionStorage.getItem(COLLECTION_ORIGIN_KEY);
    if (!stored) return;
    const origin = JSON.parse(stored);
    if (origin?.listing !== listing || !isCollectionSlug(origin.collection)) return;
    window.sessionStorage.removeItem(COLLECTION_ORIGIN_KEY);
    return origin.collection;
  } catch {
    // The Apply request still works without attribution.
  }
}
