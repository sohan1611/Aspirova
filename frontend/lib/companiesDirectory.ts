export const COMPANIES_PAGE_SIZE = 120;

export const COMPANIES_DIRECTORY_DESCRIPTION =
  "Browse companies with active internships and jobs auto-discovered from public career pages.";

export function totalCompanyPages(total: number): number {
  return Math.max(1, Math.ceil(total / COMPANIES_PAGE_SIZE));
}

export function sliceCompanyPage<T>(companies: readonly T[], page: number): T[] {
  const start = (page - 1) * COMPANIES_PAGE_SIZE;
  return companies.slice(start, start + COMPANIES_PAGE_SIZE);
}
