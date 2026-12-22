"use client";

import { ChevronDown } from "lucide-react";
import { useState } from "react";
import { CollegePicker } from "@/components/CollegePicker";
import { CountryPicker } from "@/components/CountryPicker";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type { Country } from "@/lib/countries";

interface CollegeFieldProps {
  college: string;
  onCollegeChange: (college: string) => void;
  /** False until the stored country can be read. */
  hydrated: boolean;
  country: Country | undefined;
  onCountrySelect: (code: string) => void;
  /** True after a country change that kept the old college. */
  countryNotice: boolean;
  onCountryNoticeClose: () => void;
}

/** Choose a college from the list for a country, or type it in. */
export default function CollegeField({
  college,
  onCollegeChange,
  hydrated,
  country,
  onCountrySelect,
  countryNotice,
  onCountryNoticeClose,
}: CollegeFieldProps) {
  const [entryMode, setEntryMode] = useState<"list" | "manual">("list");

  function handleCountrySelect(code: string) {
    onCountrySelect(code);
    setEntryMode("list");
  }

  return (
    <div className="grid content-start gap-2.5">
      {!hydrated ? (
        <Button
          id="account-college"
          type="button"
          variant="outline"
          disabled
          className="w-full justify-between font-normal"
        >
          <span className="min-w-0 flex-1 truncate text-left">
            {college.trim() ? college : "Select your college"}
          </span>
          <ChevronDown
            className="shrink-0 text-muted-foreground"
            aria-hidden="true"
          />
        </Button>
      ) : entryMode === "manual" ? (
        <>
          <Input
            id="account-college"
            value={college}
            maxLength={120}
            onChange={(event) => onCollegeChange(event.target.value)}
            placeholder="Your college"
          />
          <Button
            type="button"
            variant="link"
            size="xs"
            className="min-h-11 w-fit px-0 text-muted-foreground sm:h-auto sm:min-h-0"
            onClick={() => setEntryMode("list")}
          >
            Choose from list
          </Button>
        </>
      ) : country ? (
        <CollegePicker
          id="account-college"
          countryCode={country.code}
          value={college}
          onSelect={onCollegeChange}
          onOther={() => setEntryMode("manual")}
        />
      ) : (
        <>
          <CountryPicker value={null} onSelect={handleCountrySelect}>
            <Button
              id="account-college"
              type="button"
              variant="outline"
              className="w-full justify-between font-normal"
            >
              <span>Choose your country</span>
              <ChevronDown
                className="shrink-0 text-muted-foreground"
                aria-hidden="true"
              />
            </Button>
          </CountryPicker>
          <Button
            type="button"
            variant="link"
            size="xs"
            className="min-h-11 w-fit px-0 text-muted-foreground sm:h-auto sm:min-h-0"
            onClick={() => setEntryMode("manual")}
          >
            Enter manually
          </Button>
        </>
      )}
      {hydrated && country && entryMode === "list" && (
        <div className="flex flex-wrap items-center gap-1 text-xs text-muted-foreground">
          <span>Showing colleges in {country.name}</span>
          <span aria-hidden="true">·</span>
          <CountryPicker
            value={country.code}
            onSelect={handleCountrySelect}
          >
            <Button
              type="button"
              variant="link"
              size="xs"
              className="min-h-11 px-0 text-xs text-muted-foreground sm:h-auto sm:min-h-0"
            >
              Change
            </Button>
          </CountryPicker>
          <p className="basis-full">Your country is saved to your account, so it follows you across devices.</p>
        </div>
      )}
      {countryNotice && country && (
        <div role="status" className="text-xs text-muted-foreground">
          <p>{college} is still selected. Keep it, or choose a college in {country.name}.</p>
          <div className="mt-1 flex gap-2">
            <Button type="button" variant="link" size="xs" onClick={onCountryNoticeClose}>Keep it</Button>
            <Button type="button" variant="link" size="xs" onClick={() => { onCollegeChange(""); onCountryNoticeClose(); }}>Choose a new college</Button>
          </div>
        </div>
      )}
    </div>
  );
}
