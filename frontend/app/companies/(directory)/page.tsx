import type { Metadata } from "next";
import CompanyDirectory from "@/components/CompanyDirectory";
import { getCompanies } from "@/lib/api";
import { withBuildFallback } from "@/lib/buildFallback";
import { COMPANIES_DIRECTORY_DESCRIPTION } from "@/lib/companiesDirectory";

// Keep this literal in sync with the getCompanies fetch window.
export const revalidate = 86400;

export async function generateMetadata(): Promise<Metadata> {
  return {
    title: "Browse companies hiring",
    description: COMPANIES_DIRECTORY_DESCRIPTION,
    alternates: { canonical: "/companies" },
    openGraph: {
      title: "Browse companies hiring - Aspirova",
      description: COMPANIES_DIRECTORY_DESCRIPTION,
      type: "website",
      url: "/companies",
    },
  };
}

export default async function CompaniesPage() {
  const { data: companies } = await withBuildFallback(getCompanies, data => data.length);
  return <CompanyDirectory companies={companies} page={1} />;
}
