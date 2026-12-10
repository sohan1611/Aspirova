"use client";

import { Loader2 } from "lucide-react";
import { useSearchParams } from "next/navigation";
import { useMemo, useState } from "react";
import EligibilityFilters from "@/components/EligibilityFilters";
import RoleSignalFilters from "@/components/RoleSignalFilters";
import { activeSingleValue, activeValues, countedStatusLabel, setRepeatedParam } from "@/components/CountedAdvancedFilterShell";
import { CountedMultiSelectGroup, CountedSingleSelectGroup, FilterPanelSection, type CountedFilterOption } from "@/components/CountedFilterControls";
import { useFeedNavigation } from "@/components/FeedNavigation";
import type { OpportunityListingFacetsData, OpportunityListingFacetsStatus } from "@/components/OpportunityListingFilters";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Separator } from "@/components/ui/separator";
import { ELIGIBILITY_FILTER_KEYS } from "@/lib/eligibility";
import { opportunityListingHref, type OpportunityListingPath } from "@/lib/opportunityListingQuery";
import { ROLE_FILTER_KEYS } from "@/lib/roleSignalQuery";

function companyOptions(data: OpportunityListingFacetsData | null) {
  if (data?.facets.company_counts?.length) return data.facets.company_counts;
  return (data?.facets.companies ?? []).map((company) => ({
    value: company,
    label: company,
    count: undefined,
  }));
}

export default function OpportunityListingAdvancedPanel({
  basePath,
  data,
  facetsStatus,
  isPending,
  idPrefix,
  hasActiveFilters,
  sources,
  experiences,
  onClose,
}: {
  basePath: OpportunityListingPath;
  data: OpportunityListingFacetsData | null;
  facetsStatus: OpportunityListingFacetsStatus;
  isPending: boolean;
  idPrefix: string;
  hasActiveFilters: boolean;
  sources: CountedFilterOption[];
  experiences: CountedFilterOption[];
  onClose?: () => void;
}) {
  const searchParams = useSearchParams();
  const { navigate } = useFeedNavigation();
  const [companySearch, setCompanySearch] = useState("");

  function commit(params: URLSearchParams) {
    params.delete("page");
    navigate(opportunityListingHref(basePath, params));
  }

  function toggleCompany(value: string) {
    const params = new URLSearchParams(searchParams.toString());
    const values = activeValues(searchParams, "company");
    const nextValues = values.includes(value)
      ? values.filter((currentValue) => currentValue !== value)
      : [...values, value];
    setRepeatedParam(params, "company", nextValues);
    commit(params);
  }

  function setSingleParam(key: string, value: string | null) {
    const params = new URLSearchParams(searchParams.toString());
    if (value) params.set(key, value);
    else params.delete(key);
    commit(params);
  }

  function clearAdvancedFilters() {
    const params = new URLSearchParams(searchParams.toString());
    for (const key of ["company", "source", "experience", ...ROLE_FILTER_KEYS, ...ELIGIBILITY_FILTER_KEYS] as const) {
      params.delete(key);
    }
    commit(params);
    onClose?.();
  }

  const companies = companyOptions(data);
  const companyNeedle = companySearch.trim().toLowerCase();
  const visibleCompanies = useMemo(() => {
    if (!companyNeedle) return companies;
    return companies.filter((option) =>
      option.label.toLowerCase().includes(companyNeedle),
    );
  }, [companies, companyNeedle]);
  const emptyLabel = countedStatusLabel(facetsStatus);

  return (
    <div aria-busy={isPending} className="space-y-5 p-4">
      {facetsStatus === "loading" && (
        <p className="flex items-center gap-2 text-sm text-muted-foreground" role="status">
          <Loader2
            className="h-4 w-4 animate-spin motion-reduce:animate-none"
            aria-hidden="true"
          />
          Loading counts...
        </p>
      )}
      {facetsStatus === "error" && (
        <p className="text-sm text-muted-foreground" role="status">
          Counts unavailable.
        </p>
      )}

      {(basePath === "/jobs" || basePath === "/internships") && (
        <RoleSignalFilters
          searchParams={searchParams}
          onChange={setSingleParam}
          internships={basePath === "/internships"}
          disabled={isPending}
          idPrefix={idPrefix}
        />
      )}

      <EligibilityFilters searchParams={searchParams} onChange={commit} disabled={isPending} idPrefix={idPrefix} />

      <FilterPanelSection title="Company">
        <div className="grid gap-3">
          <Label htmlFor={`${idPrefix}-company-search`} className="sr-only">
            Search companies
          </Label>
          <Input
            id={`${idPrefix}-company-search`}
            type="search"
            placeholder="Search companies"
            value={companySearch}
            disabled={isPending}
            onChange={(event) => setCompanySearch(event.target.value)}
          />
          <CountedMultiSelectGroup
            label="Company"
            options={visibleCompanies}
            values={activeValues(searchParams, "company")}
            onToggle={toggleCompany}
            disabled={isPending}
            emptyLabel={companyNeedle ? "No company matches" : emptyLabel}
          />
        </div>
      </FilterPanelSection>

      <FilterPanelSection title="Source">
        <CountedSingleSelectGroup
          label="Source"
          options={sources}
          value={activeSingleValue(searchParams, "source")}
          onSelect={(value) => setSingleParam("source", value)}
          disabled={isPending}
          emptyLabel={emptyLabel}
        />
      </FilterPanelSection>

      <FilterPanelSection title="Experience">
        <CountedSingleSelectGroup
          label="Experience"
          options={experiences}
          value={activeSingleValue(searchParams, "experience")}
          onSelect={(value) => setSingleParam("experience", value)}
          disabled={isPending}
          emptyLabel={emptyLabel}
        />
      </FilterPanelSection>

      {hasActiveFilters && (
        <>
          <Separator />
          <div className="flex justify-end">
            <Button
              type="button"
              variant="ghost"
              size="sm"
              disabled={isPending}
              onClick={clearAdvancedFilters}
            >
              Clear all
            </Button>
          </div>
        </>
      )}
    </div>
  );
}
