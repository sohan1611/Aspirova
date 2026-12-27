// The API refuses listing pages past this one, so an address beyond it renders
// the ordinary not-found page instead of an error.
export const MAX_PAGE = 10_000;

// Path-based pagination for the ISR landing pages. A page that reads
// `searchParams` can never be statically rendered, so `?page=N` is what forced
// those routes to be per-request; moving the page number into the path is what
// makes them cacheable. Page 1 stays on the bare basePath so the canonical URL
// is unchanged. Mirrors the same shape used by /companies/[slug]/page/[n].
export function buildPagePath(basePath: string, page: number): string {
  return page <= 1 ? basePath : `${basePath}/page/${page}`;
}
