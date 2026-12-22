import { cn } from "@/lib/utils";

export function OptionGrid({
  labelledBy,
  options,
  isSelected,
  onSelect,
}: {
  labelledBy: string;
  options: readonly { key: string; label: string }[];
  isSelected: (key: string) => boolean;
  onSelect: (key: string) => void;
}) {
  return (
    <div className="grid gap-2 sm:grid-cols-2" role="group" aria-labelledby={labelledBy}>
      {options.map((option) => {
        const selected = isSelected(option.key);

        return (
          <button
            key={option.key}
            type="button"
            aria-pressed={selected}
            onClick={() => onSelect(option.key)}
            className={cn(
              "flex min-h-11 items-center justify-between gap-3 rounded-md border px-3 py-2 text-left text-sm font-medium transition-[background-color,border-color,color,box-shadow] duration-200 ease-[var(--ease-premium)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring sm:min-h-10",
              selected
                ? "border-primary bg-primary/10 text-foreground"
                : "border-border bg-background text-muted-foreground hover:border-primary/40 hover:text-foreground",
            )}
          >
            <span>{option.label}</span>
            <span
              aria-hidden="true"
              className={cn(
                "flex size-4 shrink-0 items-center justify-center rounded-full border text-[0.625rem] leading-none",
                selected
                  ? "border-primary bg-primary text-primary-foreground"
                  : "border-muted-foreground/50",
              )}
            >
              {selected ? "✓" : null}
            </span>
          </button>
        );
      })}
    </div>
  );
}
