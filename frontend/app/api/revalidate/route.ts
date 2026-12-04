import { createHash, timingSafeEqual } from "node:crypto";

import { revalidatePath, revalidateTag } from "next/cache";

import { PAGINATED_LANDING_PATHS, REVALIDATABLE_LIST_PATHS } from "@/lib/landing";

const MAX_BATCH_SIZE = 500;
const MAX_SLUG_LENGTH = 120;
// Slugs come from `_slugify`; anything outside this shape is not a real slug and
// could invalidate another path when interpolated.
const SLUG_PATTERN = /^[a-z0-9][a-z0-9-]*$/;
// List paths are matched by exact membership, never interpolated. The caller only
// ever gets to pick from this set, so a compromised or buggy crawler cannot
// invalidate arbitrary routes - the same reasoning as SLUG_PATTERN above.
const EXTRA_PATHS = new Map<string, { patterns?: string[]; tags?: string[]; indirect?: boolean }>([
  ["/", { tags: ["feed", "trending", "stats"] }],
  ["/jobs", { patterns: ["/jobs/in/[place]", "/jobs/role/[role]"] }],
  ["/internships", { patterns: ["/internships/in/[place]", "/internships/role/[role]"] }],
  ["/companies", { patterns: ["/companies/(directory)/page/[n]", "/companies/[slug]", "/companies/[slug]/page/[n]"], tags: ["companies", "company"] }],
  ["/calendar", { tags: ["calendar"] }],
  ["/programmes", { tags: ["programmes"] }],
  ["/research", {}],
  ["/programme/[slug]", { patterns: ["/programme/[slug]"], tags: ["programme"], indirect: true }],
  ["/opportunity/[slug]", { patterns: ["/opportunity/[slug]", "/opportunity/[slug]/opengraph-image"], tags: ["opportunity"], indirect: true }],
  ["/opportunity/sitemap", { tags: ["opportunity-sitemap"], indirect: true }],
  ["/sitemap.xml", { tags: ["sitemap"] }],
  ["/pricing", { tags: ["plans"] }],
]);
const ALLOWED_PATHS: ReadonlySet<string> = new Set([...REVALIDATABLE_LIST_PATHS, ...EXTRA_PATHS.keys()]);
// Only these have a /page/[n] segment to invalidate alongside the base path.
const PAGINATED_PATHS: ReadonlySet<string> = new Set(PAGINATED_LANDING_PATHS);
const NO_STORE = { "Cache-Control": "private, no-store" };

function isAuthorized(request: Request, secret: string): boolean {
  const authorization = request.headers.get("authorization");

  if (!authorization?.startsWith("Bearer ")) {
    return false;
  }

  const suppliedSecret = createHash("sha256").update(authorization.slice("Bearer ".length)).digest();
  const expectedSecret = createHash("sha256").update(secret).digest();
  return timingSafeEqual(suppliedSecret, expectedSecret);
}

export async function POST(request: Request) {
  const secret = process.env.REVALIDATE_SECRET;

  if (!secret) {
    return Response.json({ error: "Revalidation is not configured" }, { status: 503, headers: NO_STORE });
  }

  if (!isAuthorized(request, secret)) {
    return new Response(null, { status: 401, headers: NO_STORE });
  }

  let body: unknown;

  try {
    body = await request.json();
  } catch {
    return Response.json({ error: "Invalid request body" }, { status: 400, headers: NO_STORE });
  }

  if (typeof body !== "object" || body === null) {
    return Response.json({ error: "Invalid request body" }, { status: 400, headers: NO_STORE });
  }

  // `slugs` stays optional so an existing slugs-only caller is unaffected, and
  // `paths` can be sent on its own. A payload carrying neither is still a 400.
  const rawSlugs = "slugs" in body && Array.isArray(body.slugs) ? body.slugs : null;
  const rawPaths = "paths" in body && Array.isArray(body.paths) ? body.paths : null;

  if (rawSlugs === null && rawPaths === null) {
    return Response.json({ error: "Invalid request body" }, { status: 400, headers: NO_STORE });
  }

  const uniqueSlugs = new Set<string>();

  for (const slug of (rawSlugs ?? []).slice(0, MAX_BATCH_SIZE)) {
    if (typeof slug !== "string" || slug.trim().length === 0) {
      continue;
    }

    if (slug.length > MAX_SLUG_LENGTH || !SLUG_PATTERN.test(slug)) {
      continue;
    }

    uniqueSlugs.add(slug);
  }

  const uniquePaths = new Set<string>();

  for (const path of (rawPaths ?? []).slice(0, MAX_BATCH_SIZE)) {
    if (typeof path === "string" && ALLOWED_PATHS.has(path)) {
      uniquePaths.add(path);
    }
  }

  for (const slug of uniqueSlugs) {
    revalidatePath(`/opportunity/${slug}`);
    revalidatePath(`/opportunity/${slug}/opengraph-image`);
  }

  for (const path of uniquePaths) {
    const extra = EXTRA_PATHS.get(path);
    if (!extra?.indirect) revalidatePath(path);
    for (const pattern of extra?.patterns ?? []) revalidatePath(pattern, "page");
    for (const tag of extra?.tags ?? []) revalidateTag(tag, { expire: 0 });

    // Revalidating "/jobs" does not touch "/jobs/page/2" - a dynamic segment has
    // to be invalidated by its route pattern. Without this the paginated pages
    // would stay stale until their own 6h window expired. "/" and "/competitions"
    // have no such segment, so they are skipped here rather than invalidating a
    // route pattern that does not exist.
    if (PAGINATED_PATHS.has(path)) {
      revalidatePath(`${path}/page/[n]`, "page");
    }
  }

  return Response.json({
    revalidated: uniqueSlugs.size,
    paths: uniquePaths.size,
    // Legacy response field counts opportunity entries marked for revalidation.
    purged: uniqueSlugs.size,
  }, { headers: NO_STORE });
}
