import type { AccountMe } from "@/lib/types";

export type ExposureValues = {
  experience: string;
  notes: string;
};

export const EMPTY_EXPOSURE: ExposureValues = {
  experience: "",
  notes: "",
};

export function toExposureValues(exposure: AccountMe["exposure"]): ExposureValues {
  return {
    experience: exposure?.experience ?? "",
    notes: exposure?.notes ?? "",
  };
}

export function toSavedExposure(exposure: ExposureValues): NonNullable<AccountMe["exposure"]> {
  return {
    experience: exposure.experience.trim() || null,
    notes: exposure.notes.trim() || null,
  };
}

export function areExposuresEqual(left: ExposureValues, right: ExposureValues): boolean {
  const savedLeft = toSavedExposure(left);
  const savedRight = toSavedExposure(right);

  return (
    savedLeft.experience === savedRight.experience && savedLeft.notes === savedRight.notes
  );
}
