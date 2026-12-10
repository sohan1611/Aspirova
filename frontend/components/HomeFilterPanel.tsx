"use client";

import { ChevronDown } from "lucide-react";
import { useSearchParams } from "next/navigation";
import EligibilityFilters from "@/components/EligibilityFilters";
import FacetPicker from "@/components/FacetPicker";
import { useFeedNavigation } from "@/components/FeedNavigation";
import RoleSignalFilters from "@/components/RoleSignalFilters";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Separator } from "@/components/ui/separator";
import { CATEGORY_OPTIONS, SOURCE_OPTIONS, EXPERIENCE_OPTIONS, REMOTE_OPTIONS, TOP_OPTIONS } from "@/lib/homeFilterOptions";
import { summarizeLocation } from "@/lib/location";
import type { Facets } from "@/lib/types";
import { cn } from "@/lib/utils";

function locationLabel(raw: string): string {
  const { short, hiddenCount } = summarizeLocation(raw);
  return `${short ?? ""}${hiddenCount > 0 ? ` +${hiddenCount} more` : ""}`;
}

function multiFacetButtonLabel(
  label: "company" | "location",
  values: string[],
): string {
  if (values.length === 0) return `Any ${label}`;
  if (values.length === 1) return label === "location" ? locationLabel(values[0]) : values[0];
  return `${values.length} ${label === "company" ? "companies" : "locations"}`;
}

function SegmentedGroup({
  label,
  options,
  active,
  onSelect,
  disabled = false,
}: {
  label: string;
  options: { value: string | null; label: string }[];
  active: string | null;
  onSelect: (value: string | null) => void;
  disabled?: boolean;
}) {
  return (
    <div
      role="group"
      aria-label={label}
      className="inline-flex max-w-full flex-wrap gap-2"
    >
      {options.map((option) => {
        const isActive = option.value === active;
        return (
          <button
            key={option.label}
            type="button"
            aria-pressed={isActive}
            disabled={disabled}
            onClick={() => onSelect(option.value)}
            className={cn(
              "whitespace-nowrap min-h-11 rounded-full border px-3 py-1.5 sm:min-h-9 text-sm font-medium transition-[background-color,color,box-shadow] duration-200 ease-[var(--ease-premium)] disabled:cursor-wait",
              isActive
                ? "border-primary bg-primary text-primary-foreground"
                : "border-border bg-card text-muted-foreground hover:bg-secondary hover:text-foreground",
            )}
          >
            {option.label}
          </button>
        );
      })}
    </div>
  );
}

export default function HomeFilterPanel({
  hasFilters,
  isPending,
  facets,
  facetsLoading,
  facetError,
  selectedLocations,
  selectedCompanies,
  locationPickerOpen,
  companyPickerOpen,
  handleLocationPickerOpenChange,
  handleCompanyPickerOpenChange,
  commitMultiParam,
  updateParam,
  clearFilters,
}: {
  hasFilters: boolean;
  isPending: boolean;
  facets: Facets | null;
  facetsLoading: boolean;
  facetError: string | null;
  selectedLocations: string[];
  selectedCompanies: string[];
  locationPickerOpen: boolean;
  companyPickerOpen: boolean;
  handleLocationPickerOpenChange: (open: boolean) => void;
  handleCompanyPickerOpenChange: (open: boolean) => void;
  commitMultiParam: (key: "company" | "location", values: string[]) => void;
  updateParam: (key: string, value: string | null) => void;
  clearFilters: () => void;
}) {
  const searchParams = useSearchParams();
  const { navigate } = useFeedNavigation();
  const top = searchParams.get("top");

  return (
    <div className="space-y-5">
      <EligibilityFilters searchParams={searchParams} disabled={isPending} idPrefix="home-eligibility" onChange={(params) => {
        params.delete("page");
        navigate("/?" + params.toString());
      }} />
      <div className="space-y-2">
        <p className="eyebrow">Category</p>
        <SegmentedGroup
          label="Category"
          options={CATEGORY_OPTIONS}
          active={searchParams.get("category")}
          onSelect={(value) => updateParam("category", value)}
          disabled={isPending}
        />
      </div>

      {(!searchParams.get("category") || ["internship", "job"].includes(searchParams.get("category") ?? "")) && (
        <RoleSignalFilters
          searchParams={searchParams}
          onChange={updateParam}
          internships={searchParams.get("category") === "internship"}
          disabled={isPending}
          idPrefix="home-role-filter"
        />
      )}

      <div className="space-y-2">
        <p className="eyebrow">Source</p>
        <SegmentedGroup
          label="Source"
          options={SOURCE_OPTIONS}
          active={searchParams.get("source")}
          onSelect={(value) => updateParam("source", value)}
          disabled={isPending}
        />
      </div>

      <div className="space-y-2">
        <Label htmlFor="filter-experience" className="eyebrow">
          Experience
        </Label>
        <Select
          value={searchParams.get("experience") ?? "all"}
          disabled={isPending}
          onValueChange={(value) =>
            updateParam("experience", value === "all" ? null : value)
          }
        >
          <SelectTrigger id="filter-experience" aria-label="Experience">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {EXPERIENCE_OPTIONS.map((option) => (
              <SelectItem key={option.label} value={option.value ?? "all"}>
                {option.label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>

      <div className="space-y-2">
        <p className="eyebrow">Work mode</p>
        <SegmentedGroup
          label="Work mode"
          options={REMOTE_OPTIONS}
          active={searchParams.get("remote")}
          onSelect={(value) => updateParam("remote", value)}
          disabled={isPending}
        />
      </div>

      <div className="space-y-2">
        <p className="eyebrow">Location</p>
        <FacetPicker
          label="location"
          options={facets?.locations ?? []}
          values={selectedLocations}
          open={locationPickerOpen}
          onOpenChange={handleLocationPickerOpenChange}
          onApply={(next) => commitMultiParam("location", next)}
          isLoading={facetsLoading}
          error={facetError}
          trigger={
            <Button
              type="button"
              variant="outline"
              disabled={isPending}
              aria-label="Choose location filter"
              className="w-full justify-between"
            >
              <span
                className="min-w-0 truncate text-left"
                title={selectedLocations.length === 1 ? summarizeLocation(selectedLocations[0]).full ?? undefined : undefined}
              >
                {multiFacetButtonLabel("location", selectedLocations)}
              </span>
              <ChevronDown
                className="h-4 w-4 shrink-0 text-muted-foreground"
                aria-hidden="true"
              />
            </Button>
          }
        />
      </div>

      <div className="space-y-2">
        <p className="eyebrow">Company</p>
        <FacetPicker
          label="company"
          options={facets?.companies ?? []}
          values={selectedCompanies}
          open={companyPickerOpen}
          onOpenChange={handleCompanyPickerOpenChange}
          onApply={(next) => commitMultiParam("company", next)}
          isLoading={facetsLoading}
          error={facetError}
          trigger={
            <Button
              type="button"
              variant="outline"
              disabled={isPending}
              aria-label="Choose company filter"
              className="w-full justify-between"
            >
              <span className="min-w-0 truncate text-left">
                {multiFacetButtonLabel("company", selectedCompanies)}
              </span>
              <ChevronDown
                className="h-4 w-4 shrink-0 text-muted-foreground"
                aria-hidden="true"
              />
            </Button>
          }
        />
      </div>

      <div className="space-y-2">
        <p className="eyebrow">Top companies</p>
        <SegmentedGroup
          label="Top companies"
          options={TOP_OPTIONS}
          active={TOP_OPTIONS.some((option) => option.value === top) ? top : null}
          onSelect={(value) => updateParam("top", value)}
          disabled={isPending}
        />
      </div>

      {hasFilters && (
        <>
          <Separator />
          <div className="flex justify-end">
            <Button
              type="button"
              variant="ghost"
              size="sm"
              disabled={isPending}
              onClick={clearFilters}
            >
              Clear all
            </Button>
          </div>
        </>
      )}
    </div>
  );
}
