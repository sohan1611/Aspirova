import type { Metadata } from "next";
import Link from "next/link";
import { getTrustSummary } from "@/lib/api";
import { withBuildFallback } from "@/lib/buildFallback";
import type { TrustSource } from "@/lib/types";


// Hourly, like the API's own cache. A shorter value would rewrite this page all day.
export const revalidate = 3600;

export const metadata: Metadata = {
  title: "Trust Center",
  description: "See how Aspirova checks listings, which sources are working, and how to report a problem.",
  alternates: { canonical: "/trust" },
};

const STATE_LABELS: Record<TrustSource["state"], string> = {
  working: "Working",
  partial: "Partly working",
  disrupted: "Disrupted",
  unknown: "No recent evidence",
};

const crawlDate = new Intl.DateTimeFormat("en-GB", { dateStyle: "medium", timeStyle: "short", timeZone: "UTC" });

function number(value: number | null | undefined) {
  return value == null ? "Not available" : value.toLocaleString("en-IN");
}

function fraction(count: number | null | undefined, total: number | null | undefined) {
  return count == null || total == null ? "Not available" : number(count) + " of " + number(total);
}

export default async function TrustPage() {
  const { data } = await withBuildFallback(getTrustSummary, summary => summary.sources.length);
  const metrics = [
    { label: "Open listings", value: number(data?.open_listings), definition: "Listings in the open catalogue. They have no known closure or elapsed deadline and meet our freshness and listing checks." },
    { label: "Checked within target", value: fraction(data?.within_target, data?.freshness_population), definition: "Listings seen in a crawl or confirmed open at the destination within the source’s target time. The freshness report also counts listings held back because their confirmation is old or missing." },
    { label: "Unconfirmed", value: fraction(data?.unconfirmed, data?.freshness_population), definition: "Listings in that same freshness report with an older confirmation or no recorded confirmation. They may have closed." },
    { label: "Coverage for the 95% target", value: fraction(data?.target_within, data?.target_population), definition: "The target covers sources with stable coverage. Workday and rolling job feeds are reported separately from this target." },
  ];
  return (
    <main className="mx-auto w-full max-w-5xl space-y-10 px-4 py-10 sm:px-6 sm:py-14">
      <header className="max-w-3xl">
        <h1 className="font-serif text-4xl font-bold sm:text-5xl">Trust Center</h1>
        <p className="mt-4 text-muted-foreground">See where listings come from and how recently we could confirm them.</p>
      </header>
      <dl className="grid gap-4 sm:grid-cols-2">
        {metrics.map(metric => <div key={metric.label} className="rounded-lg border border-border bg-card p-4">
          <dt>{metric.label}</dt>
          <dd className="text-xl font-semibold">{metric.value}</dd>
          <dd className="mt-2 text-sm text-muted-foreground">{metric.definition}</dd>
        </div>)}
      </dl>
      <section aria-labelledby="trust-sources">
        <h2 id="trust-sources" className="font-serif text-2xl font-bold">Sources</h2>
        {!data?.sources?.length && <p className="mt-3">Source status is not available.</p>}
        <ul className="mt-4 grid gap-3 sm:grid-cols-2">
          {data?.sources?.map(source => (
            <li key={source.name} className="rounded-lg border border-border bg-card p-4 text-sm">
              <h3 className="text-base font-semibold">{source.name}</h3>
              <p className="text-muted-foreground">{source.type}</p>
              <p className="mt-2">{source.covers}</p>
              <p>{STATE_LABELS[source.state]}</p>
              {source.boards_checked != null && source.boards_total != null &&
                <p>{"Reached " + fraction(source.boards_checked, source.boards_total) + " employer pages in the last crawl."}</p>}
              <p>{"Open listings: " + number(source.open_listings)}</p>
              <p>{"Last completed crawl: " + (source.last_completed_at ? crawlDate.format(new Date(source.last_completed_at)) + " UTC" : "Not available")}</p>
              <p className="mt-2 text-muted-foreground">{source.limitation}</p>
            </li>
          ))}
        </ul>
      </section>
      <section className="space-y-3" aria-labelledby="trust-checks">
        <h2 id="trust-checks" className="font-serif text-2xl font-bold">What we check</h2>
        <p>When a link check succeeds, the link opens the listing. Employer verification is a separate check. Confirm the details on the source page before applying.</p>
        <p>“Not recently confirmed” means the last positive check is older than the target for that source, or we have no positive check. The listing may have closed.</p>
        <p>When a stated deadline passes or we have reliable evidence of closure, we take the listing out of open results. Its page can still show that it closed.</p>
      </section>
      <section className="space-y-3" aria-labelledby="trust-reports">
        <h2 id="trust-reports" className="font-serif text-2xl font-bold">Reports and corrections</h2>
        <p>Use the report button on a listing or <Link className="underline" href="/report">send a report</Link>. The founder reviews reports within 2 days.</p>
        <p>Keep the receipt to <Link className="underline" href="/report/status">follow your report</Link>. When we correct a listing, its page shows a correction.</p>
      </section>
    </main>
  );
}
