import type { ProgrammeEditionItem, ProgrammeListItem } from "@/lib/types";

export type ProgrammeCardData = Pick<
  ProgrammeListItem, "slug" | "name" | "organiser" | "company" | "category" | "country" | "url" | "description" | "typical_window"
> & {
  current_edition: Pick<ProgrammeEditionItem, "status" | "opens_at" | "closes_at" | "closes_precision" | "closes_timezone" | "notes"> | null;
};

export function programmeCardData(programme: ProgrammeListItem): ProgrammeCardData {
  const { slug, name, organiser, company, category, country, url, description, typical_window, current_edition } = programme;
  return {
    slug, name, organiser, category, country, url, description, typical_window,
    company: company ? { slug: company.slug, name: company.name, domain: company.domain, logo_url: company.logo_url } : null,
    current_edition: current_edition ? {
      status: current_edition.status,
      opens_at: current_edition.opens_at,
      closes_at: current_edition.closes_at,
      closes_precision: current_edition.closes_precision,
      closes_timezone: current_edition.closes_timezone,
      notes: current_edition.notes,
    } : null,
  };
}
