import { buildSitemapIndex, getOpportunitySitemapIds } from "@/lib/sitemap";

export const dynamic = "force-static";
export const revalidate = 86400;

export async function GET(): Promise<Response> {
  const ids = await getOpportunitySitemapIds();
  const paths = ["/sitemap.xml", ...ids.map(({ id }) => `/opportunity/sitemap/${id}.xml`)];
  return new Response(buildSitemapIndex(paths), {
    headers: { "Content-Type": "application/xml; charset=utf-8" },
  });
}
