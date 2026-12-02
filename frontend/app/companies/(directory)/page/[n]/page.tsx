import type { Metadata } from "next";
import { notFound, redirect } from "next/navigation";
import { cache } from "react";
import CompanyDirectory from "@/components/CompanyDirectory";
import { getCompanies } from "@/lib/api";
import { withBuildFallback } from "@/lib/buildFallback";
import { COMPANIES_DIRECTORY_DESCRIPTION, totalCompanyPages } from "@/lib/companiesDirectory";
import { parsePageSegment } from "@/lib/landing";
import { buildPagePath } from "@/lib/pagination";

// Keep this literal in sync with the getCompanies fetch window.
export const revalidate = 86400;

// Registers the route for on-demand ISR without prerendering anything at build
// time. Without this export, Next serves the dynamic segment per request and
// ignores the revalidate window above.
export async function generateStaticParams(): Promise<{ n: string }[]> {
  return [];
}

interface PageProps {
  params: Promise<{ n: string }>;
}

// Use the same snapshot for metadata and the page body during each render.
const loadCompanies = cache(() => withBuildFallback(getCompanies, data => data.length));

export async function generateMetadata({ params }: PageProps): Promise<Metadata> {
  const { n } = await params;
  const page = parsePageSegment(n);
  if (page <= 1) return {};

  const { data: companies } = await loadCompanies();
  if (!Number.isSafeInteger(page) || (companies && page > totalCompanyPages(companies.length))) {
    return {
      title: "Page not found",
      robots: { index: false, follow: false },
    };
  }

  const title = `Companies hiring - page ${page}`;
  const path = buildPagePath("/companies", page);
  return {
    title,
    description: COMPANIES_DIRECTORY_DESCRIPTION,
    alternates: { canonical: path },
    openGraph: {
      title: `${title} - Aspirova`,
      description: COMPANIES_DIRECTORY_DESCRIPTION,
      type: "website",
      url: path,
    },
  };
}

export default async function CompaniesPaginatedPage({ params }: PageProps) {
  const { n } = await params;
  const page = parsePageSegment(n);
  if (page <= 1) redirect("/companies");
  if (!Number.isSafeInteger(page)) notFound();

  const { data: companies } = await loadCompanies();
  if (companies && page > totalCompanyPages(companies.length)) notFound();

  return <CompanyDirectory companies={companies} page={page} />;
}
