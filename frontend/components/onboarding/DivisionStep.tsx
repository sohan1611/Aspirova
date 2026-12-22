import { OptionGrid } from "@/components/onboarding/OptionGrid";
import { StepHeading, type StepHeadingProps } from "@/components/onboarding/StepHeading";
import type { Stream } from "@/lib/taxonomy";

export function DivisionStep({
  headingId,
  headingRef,
  stream,
  selectedKey,
  onSelect,
}: StepHeadingProps & {
  stream: Stream | undefined;
  selectedKey: string | null;
  onSelect: (divisionKey: string) => void;
}) {
  return (
    <section aria-labelledby={headingId} className="space-y-3">
      <StepHeading headingId={headingId} headingRef={headingRef} title="Your specialisation">
        {stream
          ? `Choose the area within ${stream.label} that fits you best.`
          : "Choose your field first."}
      </StepHeading>
      {stream && (
        <OptionGrid
          labelledBy={headingId}
          options={stream.divisions}
          isSelected={(key) => selectedKey === key}
          onSelect={onSelect}
        />
      )}
    </section>
  );
}
