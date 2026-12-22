import { ChevronDown } from "lucide-react";
import { useId } from "react";
import { CountryPicker } from "@/components/CountryPicker";
import { OptionGrid } from "@/components/onboarding/OptionGrid";
import { StepHeading, type StepHeadingProps } from "@/components/onboarding/StepHeading";
import { Button } from "@/components/ui/button";
import { getCountry } from "@/lib/countries";
import { interestsFor, type Division, type Stream } from "@/lib/taxonomy";

export function InterestsStep({
  headingId,
  headingRef,
  stream,
  division,
  selectedKeys,
  onToggle,
  countryCode,
  onCountrySelect,
}: StepHeadingProps & {
  stream: Stream | undefined;
  division: Division | undefined;
  selectedKeys: string[];
  onToggle: (interestKey: string) => void;
  countryCode: string | null;
  onCountrySelect: (countryCode: string) => void;
}) {
  const countryLabelId = useId();
  const country = getCountry(countryCode);

  return (
    <>
      <section aria-labelledby={headingId} className="space-y-3">
        <StepHeading headingId={headingId} headingRef={headingRef} title="Your interests">
          Choose as many as you like.
        </StepHeading>
        {stream && division ? (
          <OptionGrid
            labelledBy={headingId}
            options={interestsFor(stream.key, [division.key])}
            isSelected={(key) => selectedKeys.includes(key)}
            onSelect={onToggle}
          />
        ) : (
          <p className="text-sm text-muted-foreground">
            Choose a specialisation before selecting interests.
          </p>
        )}
      </section>

      <section className="space-y-3" aria-labelledby={countryLabelId}>
        <div>
          <p id={countryLabelId} className="text-sm font-medium">
            Where are you based?
          </p>
          <p className="mt-1 text-sm text-muted-foreground">
            We&apos;ll use this for local opportunities and location filters.
          </p>
        </div>
        <CountryPicker value={countryCode} onSelect={onCountrySelect}>
          <Button type="button" variant="outline" className="w-full justify-between sm:w-auto">
            <span className="flex min-w-0 items-center gap-2">
              <span aria-hidden="true">{country?.flag ?? "🌍"}</span>
              <span className="truncate">{country?.name ?? "Choose your country"}</span>
            </span>
            <ChevronDown aria-hidden="true" />
          </Button>
        </CountryPicker>
      </section>
    </>
  );
}
