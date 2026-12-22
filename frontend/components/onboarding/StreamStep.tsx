import { OptionGrid } from "@/components/onboarding/OptionGrid";
import { StepHeading, type StepHeadingProps } from "@/components/onboarding/StepHeading";
import { STREAMS } from "@/lib/taxonomy";

export function StreamStep({
  headingId,
  headingRef,
  selectedKey,
  onSelect,
}: StepHeadingProps & {
  selectedKey: string | null;
  onSelect: (streamKey: string) => void;
}) {
  return (
    <section aria-labelledby={headingId} className="space-y-3">
      <StepHeading headingId={headingId} headingRef={headingRef} title="Your field">
        Choose the broad area you want to explore.
      </StepHeading>
      <OptionGrid
        labelledBy={headingId}
        options={STREAMS}
        isSelected={(key) => selectedKey === key}
        onSelect={onSelect}
      />
    </section>
  );
}
