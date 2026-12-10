"use client";

import type { ReactNode } from "react";
import Link from "next/link";
import { ListingEmpty, ListingSnapshotNotice } from "@/components/ListingFeedback";
import ProgrammeCard from "@/components/ProgrammeCard";
import { programmeCountLabel, type ProgrammeSearchParams } from "@/lib/programmesQuery";
import { RESEARCH_CATEGORIES, parseSelectedResearchCategories, researchCategoryHref } from "@/lib/researchQuery";
import type { ProgrammeCardData } from "@/lib/programmeCardData";
import type { Facets } from "@/lib/types";

export function ResearchCategoryLinks({ query }: { query: ProgrammeSearchParams }) {
  const selectedCategories = parseSelectedResearchCategories(query);
  return (
    <section className="mt-10 border-y border-border py-6" aria-label="Research categories">
      <p className="eyebrow">Browse by category</p>
      <div className="mt-4 flex flex-wrap gap-2">
        <Link
          href={researchCategoryHref(query)}
          prefetch={false}
          className={`inline-flex h-9 items-center rounded-md border px-3 text-sm font-medium transition-colors ${
            selectedCategories.length > 0
              ? "border-border bg-transparent text-muted-foreground hover:bg-secondary/50 hover:text-foreground"
              : "border-primary/20 bg-primary text-primary-foreground"
          }`}
        >
          All
        </Link>
        {RESEARCH_CATEGORIES.map((category) => {
          const selected = selectedCategories.includes(category.value);
          return (
            <Link
              key={category.value}
              href={researchCategoryHref(query, category.value)}
              prefetch={false}
              className={`inline-flex h-9 items-center rounded-md border px-3 text-sm font-medium transition-colors ${
                selected
                  ? "border-primary/20 bg-primary text-primary-foreground"
                  : "border-border bg-transparent text-muted-foreground hover:bg-secondary/50 hover:text-foreground"
              }`}
            >
              {category.label}
            </Link>
          );
        })}
      </div>
    </section>
  );
}

export function ResearchResultsHeading({ total, unavailable = false, children }: {
  total: number | null;
  unavailable?: boolean;
  children?: ReactNode;
}) {
  return (
    <div className="mb-5 mt-10 flex flex-wrap items-center justify-between gap-4 border-b border-border pb-4">
      <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-2">
        <p className="eyebrow">Research programmes</p>
        <p className="tnum text-sm text-muted-foreground">
          {unavailable ? "Programmes unavailable" : total === null ? "Loading programmes" : programmeCountLabel(total)}
        </p>
      </div>
      {children}
    </div>
  );
}

export function ResearchGrid({ data, query = "", facets }: {
  data: { items: ProgrammeCardData[]; loadedAt: number; expiresAt: number };
  query?: string;
  facets?: Facets | null;
}) {
  return (
    <>
      <ListingSnapshotNotice loadedAt={data.loadedAt} expiresAt={data.expiresAt} />
      {data.items.length === 0 ? (
        <ListingEmpty facets={facets} pathname="/research" query={query} title="No research programmes match this view." />
      ) : (
        <section className="mt-10 grid grid-cols-1 gap-6 sm:grid-cols-2 lg:grid-cols-3" aria-label="Flagship research programs">
          {data.items.map(programme => <ProgrammeCard key={programme.slug} programme={programme} />)}
        </section>
      )}
    </>
  );
}
