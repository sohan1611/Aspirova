import type { ReactNode, Ref } from "react";

export interface StepHeadingProps {
  /** Labels the step's section and its options. */
  headingId: string;
  /** Focused by the dialog whenever the step changes. */
  headingRef: Ref<HTMLHeadingElement>;
}

export function StepHeading({
  headingId,
  headingRef,
  title,
  children,
}: StepHeadingProps & { title: string; children: ReactNode }) {
  return (
    <div>
      <h2
        ref={headingRef}
        id={headingId}
        tabIndex={-1}
        className="text-sm font-medium focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        {title}
      </h2>
      <p className="mt-1 text-sm text-muted-foreground">{children}</p>
    </div>
  );
}
