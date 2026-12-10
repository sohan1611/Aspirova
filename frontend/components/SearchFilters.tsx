"use client";

import dynamic from "next/dynamic";

import {
  ArrowUpDown,
  GraduationCap,
  Loader2,
  Search,
  SlidersHorizontal,
  X,
} from "lucide-react";
import { useSearchParams } from "next/navigation";
import { useState } from "react";
import { ELIGIBILITY_FILTER_KEYS } from "@/lib/eligibility";
import { ROLE_FILTER_KEYS, roleFilterLabel } from "@/lib/roleSignalQuery";
import { useFeedNavigation } from "@/components/FeedNavigation";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import LocationScope from "@/components/LocationScope";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { getFacets } from "@/lib/api";
import { CATEGORY_OPTIONS, SOURCE_OPTIONS, EXPERIENCE_OPTIONS, REMOTE_OPTIONS, TOP_OPTIONS } from "@/lib/homeFilterOptions";
import { summarizeLocation } from "@/lib/location";
import type { Facets } from "@/lib/types";
import { getSavedSearchParams, hasSavedSearchParams } from "@/lib/savedSearchParams";
import { cn } from "@/lib/utils";
import { parseSortParams, writeSortParams, type UiSort } from "@/lib/sortParams";

const HomeFilterPanel = dynamic(() => import("./HomeFilterPanel"), {
  loading: () => <p role="status" className="text-sm text-muted-foreground">Loading filters...</p>,
});
const EmailMatchesButton = dynamic(() => import("@/components/EmailMatchesButton"));

const FILTER_KEYS = [
  ...ROLE_FILTER_KEYS,
  ...ELIGIBILITY_FILTER_KEYS,
  "q",
  "category",
  "source",
  "experience",
  "remote",
  "location",
  "company",
  "top",
  "sort",
] as const;

interface ActiveFilterDescriptor {
  id: string;
  label: React.ReactNode;
  humanLabel: string;
  onRemove: () => void;
}

function locationLabel(raw: string): string {
  const { short, hiddenCount } = summarizeLocation(raw);
  return `${short ?? ""}${hiddenCount > 0 ? ` +${hiddenCount} more` : ""}`;
}

export default function SearchFilters() {
  const searchParams = useSearchParams();
  const { navigate, isFeedPending: isPending } = useFeedNavigation();
  const [q, setQ] = useState(searchParams.get("q") ?? "");
  const [facets, setFacets] = useState<Facets | null>(null);
  const [facetsStatus, setFacetsStatus] = useState<
    "idle" | "loading" | "loaded" | "error"
  >("idle");
  const [facetError, setFacetError] = useState<string | null>(null);
  const [locationPickerOpen, setLocationPickerOpen] = useState(false);
  const [companyPickerOpen, setCompanyPickerOpen] = useState(false);


  // Resync the search input to the URL when params change externally (Clear all / Back),
  // without remounting — so the Filter popover stays open across selections.
  // React's "adjust state during render" pattern (guarded), not an effect.
  const paramsSignature = searchParams.toString();
  const [syncedSignature, setSyncedSignature] = useState(paramsSignature);
  if (paramsSignature !== syncedSignature) {
    setSyncedSignature(paramsSignature);
    setQ(searchParams.get("q") ?? "");
  }

  const selectedLocations = searchParams
    .getAll("location")
    .map((value) => value.trim())
    .filter(Boolean);
  const selectedCompanies = searchParams
    .getAll("company")
    .map((value) => value.trim())
    .filter(Boolean);
  const { uiSort, forStudents } = parseSortParams(searchParams);
  const activeFilters: ActiveFilterDescriptor[] = FILTER_KEYS.flatMap(
    (key): ActiveFilterDescriptor[] => {
      if (key === "company" || key === "location") {
        const values = searchParams
          .getAll(key)
          .map((value) => value.trim())
          .filter(Boolean);

        return values.map((value, index) => ({
          id: `${key}:${index}:${value}`,
          label: key === "location" ? locationLabel(value) : value,
          humanLabel: `${key === "company" ? "Company" : "Location"}: ${value}`,
          onRemove: () =>
            commitMultiParam(
              key,
              values.filter((_currentValue, currentIndex) => currentIndex !== index),
            ),
        }));
      }

      const value = searchParams.get(key);
      if (value === null) return [];
      if (key === "sort" && value !== "pay" && value !== "deadline") return [];

      let humanLabel = value;
      let label: React.ReactNode = value;

      if ((ROLE_FILTER_KEYS as readonly string[]).includes(key)) {
        humanLabel = roleFilterLabel(key as typeof ROLE_FILTER_KEYS[number], value);
        label = humanLabel;
      } else if (key === "visa") {
        humanLabel = "I need visa sponsorship";
        label = humanLabel;
      } else if (key === "q") {
        humanLabel = `Search: "${value}"`;
        label = humanLabel;
      } else if (key === "category") {
        humanLabel =
          CATEGORY_OPTIONS.find((option) => option.value === value)?.label ?? value;
        label = humanLabel;
      } else if (key === "source") {
        humanLabel =
          SOURCE_OPTIONS.find((option) => option.value === value)?.label ?? value;
        label = humanLabel;
      } else if (key === "experience") {
        humanLabel =
          EXPERIENCE_OPTIONS.find((option) => option.value === value)?.label ?? value;
        label = humanLabel;
      } else if (key === "remote") {
        humanLabel =
          REMOTE_OPTIONS.find((option) => option.value === value)?.label ?? value;
        label = humanLabel;
      } else if (key === "top") {
        const topLabel =
          TOP_OPTIONS.find((option) => option.value === value)?.label ?? value;
        humanLabel = `Top ${topLabel}`;
        label = (
          <>
            Top <span className="tnum">{topLabel}</span>
          </>
        );
      } else if (key === "sort") {
        humanLabel = value === "deadline" ? "Closing soon" : "Highest paid";
        label = humanLabel;
      }

      return [{ id: key, label, humanLabel, onRemove: () => updateParam(key, null) }];
    },
  );
  const activeFilterCount = activeFilters.length;
  const hasFilters = activeFilterCount > 0;
  const savedSearchParams = getSavedSearchParams(searchParams);
  const canSaveSearch = hasSavedSearchParams(searchParams);

  function updateSort(nextSort: UiSort, nextForStudents: boolean) {
    const params = new URLSearchParams(searchParams.toString());
    writeSortParams(params, nextSort, nextForStudents);
    params.delete("page");
    const query = params.toString();
    navigate(query ? `/?${query}` : "/");
  }

  function updateParam(key: string, value: string | null) {
    const params = new URLSearchParams(searchParams.toString());
    if (value) {
      params.set(key, value);
    } else {
      params.delete(key);
    }
    params.delete("page");
    const query = params.toString();
    navigate(query ? `/?${query}` : "/");
  }

  function commitMultiParam(key: "company" | "location", values: string[]) {
    const params = new URLSearchParams(searchParams.toString());
    params.delete(key);
    for (const value of values) {
      const nextValue = value.trim();
      if (nextValue) params.append(key, nextValue);
    }
    params.delete("page");
    const query = params.toString();
    navigate(query ? `/?${query}` : "/");
  }

  function loadFacetsIfNeeded() {
    if (facetsStatus === "loading" || facetsStatus === "loaded") return;

    setFacetsStatus("loading");
    setFacetError(null);
    void getFacets()
      .then((nextFacets) => {
        setFacets(nextFacets);
        setFacetsStatus("loaded");
      })
      .catch(() => {
        setFacets({ companies: [], locations: [] });
        setFacetsStatus("error");
        setFacetError("Could not load the live list. Reopen to retry.");
      });
  }

  function handleLocationPickerOpenChange(open: boolean) {
    setLocationPickerOpen(open);
    if (open) loadFacetsIfNeeded();
  }

  function handleCompanyPickerOpenChange(open: boolean) {
    setCompanyPickerOpen(open);
    if (open) loadFacetsIfNeeded();
  }

  function handleSubmit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    updateParam("q", q || null);
  }

  function clearFilters() {
    const editSearch = searchParams.get("editSearch");
    navigate(editSearch === null ? "/" : "/?" + new URLSearchParams({ editSearch }).toString());
  }

  return (
    <div
      aria-busy={isPending}
      className={cn(
        "flex flex-col gap-3",
        isPending && "pointer-events-none cursor-progress",
      )}
    >
      {isPending && (
        <span className="sr-only" role="status">
          Updating opportunities…
        </span>
      )}
      <div className="relative flex flex-wrap items-center gap-x-3 gap-y-2">
        <form
          onSubmit={handleSubmit}
          className="flex w-full min-w-0 gap-2 sm:w-auto"
        >
          <div className="relative min-w-0 flex-1 sm:flex-none">
            <Search aria-hidden="true" className="pointer-events-none absolute top-1/2 left-3 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
            <Input
              type="search"
              aria-label="Search opportunities"
              placeholder="Search opportunities..."
              value={q}
              onChange={(e) => setQ(e.target.value)}
              className="w-full bg-card pl-9 pr-3 sm:w-72"
            />
          </div>
          <Button type="submit" disabled={isPending} className="px-3">
            Search
          </Button>
        </form>

        <div className="flex w-full min-w-0 flex-wrap items-center gap-2 sm:ml-auto sm:w-auto sm:justify-end">
          <Popover>
            <PopoverTrigger asChild>
              <Button type="button" variant="outline" disabled={isPending} aria-label="Filter opportunities" className="px-3">
                {isPending ? (
                  <Loader2
                    className="animate-spin motion-reduce:animate-none"
                    aria-hidden="true"
                  />
                ) : (
                  <SlidersHorizontal aria-hidden="true" />
                )}
                <span>Filter</span>
                {hasFilters && (
                  <Badge
                    variant="secondary"
                    className="tnum"
                    aria-label={`${activeFilterCount} active filters`}
                  >
                    {activeFilterCount}
                  </Badge>
                )}
              </Button>
            </PopoverTrigger>
            <PopoverContent
              align="end"
              aria-busy={isPending}
              className={cn(
                "max-h-(--radix-popover-content-available-height) overflow-y-auto",
                isPending && "pointer-events-none",
              )}
            >
              <HomeFilterPanel
                hasFilters={hasFilters}
                isPending={isPending}
                facets={facets}
                facetsLoading={facetsStatus === "loading"}
                facetError={facetError}
                selectedLocations={selectedLocations}
                selectedCompanies={selectedCompanies}
                locationPickerOpen={locationPickerOpen}
                companyPickerOpen={companyPickerOpen}
                handleLocationPickerOpenChange={handleLocationPickerOpenChange}
                handleCompanyPickerOpenChange={handleCompanyPickerOpenChange}
                commitMultiParam={commitMultiParam}
                updateParam={updateParam}
                clearFilters={clearFilters}
              />
            </PopoverContent>
          </Popover>

          {canSaveSearch && <EmailMatchesButton params={savedSearchParams} disabled={isPending} />}

          <LocationScope />

          <Button
            type="button"
            variant="outline"
            aria-pressed={forStudents}
            title="Internships and early-career roles first"
            disabled={isPending}
            onClick={() => updateSort(uiSort, !forStudents)}
            className={cn(
              forStudents && "border-primary bg-accent text-accent-foreground hover:bg-accent",
            )}
          >
            <GraduationCap aria-hidden="true" />
            For students
          </Button>

          <Select
            value={uiSort}
            disabled={isPending}
            onValueChange={(value) =>
              updateSort(value as UiSort, forStudents)
            }
          >
            <SelectTrigger aria-label="Sort opportunities">
              <ArrowUpDown aria-hidden="true" />
              <SelectValue>
                {uiSort === "deadline"
                  ? "Closing soon"
                  : uiSort === "pay"
                    ? "Highest paid"
                    : "Newest"}
              </SelectValue>
            </SelectTrigger>
            <SelectContent align="end">
              <SelectItem value="newest">Newest</SelectItem>
              <SelectItem value="deadline">Closing soon</SelectItem>
              <SelectItem value="pay">Highest paid</SelectItem>
            </SelectContent>
          </Select>
        </div>
      </div>

      {hasFilters && (
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          {activeFilters.map(({ id, label, humanLabel, onRemove }) => (
            <Badge
              key={id}
              variant="secondary"
              className="max-w-full gap-1 py-0.5 pr-0.5 pl-2 text-sm font-medium tracking-normal normal-case"
            >
              <span className="min-w-0 truncate" title={humanLabel}>{label}</span>
              <button
                type="button"
                aria-label={`Remove ${humanLabel} filter`}
                disabled={isPending}
                onClick={onRemove}
                className="inline-flex h-11 w-11 shrink-0 sm:h-7 sm:w-7 items-center justify-center rounded-sm text-muted-foreground transition-[color,background-color,box-shadow] duration-200 ease-[var(--ease-premium)] hover:bg-background/60 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
              >
                <X className="h-3.5 w-3.5" aria-hidden="true" />
              </button>
            </Badge>
          ))}
          <button
            type="button"
            disabled={isPending}
            onClick={clearFilters}
            className="min-h-11 sm:min-h-7 whitespace-nowrap rounded-sm px-1.5 py-1 text-sm font-medium text-muted-foreground transition-colors duration-200 ease-[var(--ease-premium)] hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background"
          >
            Clear all
          </button>
        </div>
      )}
    </div>
  );
}
