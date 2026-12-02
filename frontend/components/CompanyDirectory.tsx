import { CompaniesBuildRecovery } from "@/components/BuildListingRecovery";
import CompanyDirectoryResults from "@/components/CompanyDirectoryResults";
import SourceCompanyCard from "@/components/SourceCompanyCard";
import { EXTERNAL_COMPANIES } from "@/lib/externalCompanies";
import type { ListingSnapshot } from "@/lib/listingFetch";
import type { CompanyListItem } from "@/lib/types";

const INTRO =
  "Companies with active opportunities, auto-discovered from public company career pages; " +
  "Aspirova links out to the original source.";

export default function CompanyDirectory({ companies, page }: {
  companies: ListingSnapshot<CompanyListItem[]> | null;
  page: number;
}) {
  return (
    <main className="mx-auto w-full max-w-[1680px] px-4 py-10 sm:px-6 sm:py-14 lg:px-10 xl:px-12">
      <header className="max-w-3xl">
        <p className="eyebrow">The roster</p>
        <h1 className="mt-3 font-serif text-4xl font-bold leading-tight tracking-tight text-foreground sm:text-5xl">
          Companies hiring now
        </h1>
        <p className="mt-4 max-w-2xl text-sm leading-6 text-muted-foreground sm:text-base sm:leading-7">
          {INTRO}
        </p>
      </header>

      {page === 1 && (
        <section className="mt-10 border-y border-border py-8" aria-labelledby="marquee-title">
          <p className="eyebrow">Marquee employers</p>
          <h2
            id="marquee-title"
            className="mt-2 font-serif text-2xl font-bold leading-tight text-foreground sm:text-3xl"
          >
            Straight to the source
          </h2>
          <p className="mt-3 max-w-2xl text-sm leading-6 text-muted-foreground sm:text-base sm:leading-7">
            Roles at these giants live only on their own careers sites — we point you straight there,
            and track their flagship student programs.
          </p>
          <div className="mt-6 grid grid-cols-1 gap-6 sm:grid-cols-2 lg:grid-cols-3">
            {EXTERNAL_COMPANIES.map((company) => (
              <SourceCompanyCard key={company.slug} company={company} />
            ))}
          </div>
        </section>
      )}

      {companies ? (
        <CompanyDirectoryResults companies={companies} page={page} />
      ) : (
        <CompaniesBuildRecovery page={page} />
      )}
    </main>
  );
}
