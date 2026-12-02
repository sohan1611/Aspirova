import { Fragment } from "react";
import Link from "next/link";
import CompanyFavicon from "@/components/CompanyFavicon";
import { ListingEmpty, ListingSnapshotNotice } from "@/components/ListingFeedback";
import { Button } from "@/components/ui/button";
import { sliceCompanyPage, totalCompanyPages } from "@/lib/companiesDirectory";
import type { ListingSnapshot } from "@/lib/listingFetch";
import { buildPagePath } from "@/lib/pagination";
import type { CompanyListItem } from "@/lib/types";

const BASE_PATH = "/companies";

function openRoleLabel(count: number): string {
  return `${count} open ${count === 1 ? "role" : "roles"}`;
}

function CompanyDirectoryPager({ page, totalPages }: { page: number; totalPages: number }) {
  if (totalPages <= 1) return null;

  const pageNumbers = [...new Set([1, page - 1, page, page + 1, totalPages])]
    .filter(number => number >= 1 && number <= totalPages);

  return (
    <nav
      className="mt-8 flex flex-wrap items-center justify-center gap-3 sm:gap-4"
      aria-label="Companies pagination"
    >
      <Button variant="outline" size="sm" disabled={page === 1} asChild={page > 1}>
        {page > 1 ? (
          <Link href={buildPagePath(BASE_PATH, page - 1)} rel="prev">Previous</Link>
        ) : "Previous"}
      </Button>
      <div className="flex items-center gap-1">
        {pageNumbers.map((number, index) => (
          <Fragment key={number}>
            {index > 0 && number - pageNumbers[index - 1] > 1 && (
              <span className="px-1 text-muted-foreground" aria-hidden="true">…</span>
            )}
            <Button asChild variant={number === page ? "soft" : "outline"} size="sm">
              <Link
                href={buildPagePath(BASE_PATH, number)}
                aria-label={`Page ${number}`}
                aria-current={number === page ? "page" : undefined}
                prefetch={false}
              >
                {number}
              </Link>
            </Button>
          </Fragment>
        ))}
      </div>
      <Button variant="outline" size="sm" disabled={page === totalPages} asChild={page < totalPages}>
        {page < totalPages ? (
          <Link href={buildPagePath(BASE_PATH, page + 1)} rel="next">Next</Link>
        ) : "Next"}
      </Button>
    </nav>
  );
}

export default function CompanyDirectoryResults({ companies, page }: {
  companies: ListingSnapshot<CompanyListItem[]>;
  page: number;
}) {
  const total = companies.length;
  const totalPages = totalCompanyPages(total);
  const items = sliceCompanyPage(companies, page);

  return (
    <>
      <div className="mb-5 mt-10 flex items-center justify-between gap-4 border-b border-border pb-4">
        <p className="eyebrow">Companies</p>
        <p className="tnum text-sm text-muted-foreground">
          {page === 1
            ? `${total.toLocaleString("en-US")} ${total === 1 ? "company" : "companies"}`
            : `Page ${page} of ${totalPages}`}
        </p>
      </div>

      <ListingSnapshotNotice loadedAt={companies.loadedAt} expiresAt={companies.expiresAt} />
      {items.length > 0 ? (
        <div className="grid grid-cols-1 gap-6 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
          {items.map((company) => (
            <Link
              key={company.slug}
              href={`/companies/${encodeURIComponent(company.slug)}`}
              className="group flex min-h-44 flex-col rounded-lg border border-border bg-card p-5 shadow-soft transition-colors duration-300 ease-premium hover:border-primary/45 focus-visible:border-primary/45 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background"
            >
              <CompanyFavicon company={company} size={70} />

              <div className="mt-auto pt-6">
                <h2 className="min-w-0 break-words font-serif text-md font-bold leading-snug text-card-foreground transition-colors duration-300 ease-premium group-hover:text-primary group-focus-visible:text-primary">
                  {company.name}
                </h2>
                <p className="tnum mt-2 text-sm text-muted-foreground">
                  {openRoleLabel(company.active_count)}
                </p>
              </div>
            </Link>
          ))}
        </div>
      ) : (
        <ListingEmpty pathname={BASE_PATH} title="No companies are hiring here yet." />
      )}

      <CompanyDirectoryPager page={page} totalPages={totalPages} />
    </>
  );
}
