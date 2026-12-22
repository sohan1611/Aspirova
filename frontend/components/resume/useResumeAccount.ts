import { useEffect, useMemo, useRef, useState } from "react";
import { toast } from "@/lib/toast";
import {
  EMPTY_EXPOSURE,
  type ExposureValues,
  areExposuresEqual,
  toExposureValues,
  toSavedExposure,
} from "@/components/resume/exposure";
import { getAccount, updateAccount } from "@/lib/api";
import { storeSkillNames } from "@/lib/personalizationSkills";
import { extractSkills } from "@/lib/resumeSkills";
import {
  getSkillKey,
  MAX_PROFILE_SKILLS,
  mergeSkills,
  type ProfileSkill,
} from "@/lib/savedResume";
import type { AccountMe, ResumeMeta } from "@/lib/types";

function areSkillsEqual(left: readonly ProfileSkill[], right: readonly ProfileSkill[]): boolean {
  return (
    left.length === right.length &&
    left.every(
      (skill, index) =>
        getSkillKey(skill.name) === getSkillKey(right[index].name) &&
        skill.source === right[index].source,
    )
  );
}

// What the account stores for the resume page: skills, exposure and the saved
// resume's details. Skills and exposure also have an edited copy on the page.
export function useResumeAccount(accessToken: string, userId: string) {
  const [skills, setSkills] = useState<ProfileSkill[]>([]);
  const [savedSkills, setSavedSkills] = useState<ProfileSkill[]>([]);
  const [exposure, setExposure] = useState<ExposureValues>(EMPTY_EXPOSURE);
  const [savedExposure, setSavedExposure] = useState<ExposureValues>(EMPTY_EXPOSURE);
  const [savedResume, setSavedResume] = useState<ResumeMeta | null>(null);
  const [accountLoading, setAccountLoading] = useState(true);
  const [savingProfile, setSavingProfile] = useState(false);
  // Once the user edits exposure, a late account response must not overwrite it.
  const exposureTouchedRef = useRef(false);
  // Skills the user removed are not suggested again from resume text.
  const dismissedSkillNamesRef = useRef(new Set<string>());

  const profileIsDirty = useMemo(
    () =>
      !areSkillsEqual(skills, savedSkills) ||
      !areExposuresEqual(exposure, savedExposure),
    [exposure, savedExposure, savedSkills, skills],
  );

  useEffect(() => {
    let cancelled = false;

    getAccount(accessToken)
      .then((account) => {
        if (cancelled) return;

        const accountSkills = mergeSkills(account.skills);
        const accountExposure = toExposureValues(account.exposure);

        setSavedSkills(accountSkills);
        setSavedResume(account.resume ?? null);
        storeSkillNames(accountSkills.map((skill) => skill.name), userId);
        setSavedExposure(accountExposure);
        setSkills((currentSkills) => mergeSkills(accountSkills, currentSkills));
        setExposure((currentExposure) =>
          exposureTouchedRef.current ? currentExposure : accountExposure,
        );
        setAccountLoading(false);
      })
      .catch(() => {
        if (cancelled) return;

        setSavedSkills([]);
        setSavedExposure(EMPTY_EXPOSURE);
        setSavedResume(null);
        setAccountLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [accessToken, userId]);

  function getSuggestedSkills(text: string): ProfileSkill[] {
    return extractSkills(text).filter(
      (skill) => !dismissedSkillNamesRef.current.has(getSkillKey(skill.name)),
    );
  }

  function addSuggestedSkills(text: string) {
    const suggestedSkills = getSuggestedSkills(text);

    if (suggestedSkills.length === 0) return;

    setSkills((currentSkills) => mergeSkills(currentSkills, suggestedSkills));
  }

  // Shows the account returned by a resume save. `meta` and `nextSkills` are
  // what was sent, used when the response leaves them out.
  function applySavedResume(account: AccountMe, meta: ResumeMeta, nextSkills: ProfileSkill[]) {
    const persistedSkills = mergeSkills(account.skills ?? nextSkills);
    const accountExposure = toExposureValues(account.exposure);

    setSkills(persistedSkills);
    setSavedSkills(persistedSkills);
    storeSkillNames(persistedSkills.map((skill) => skill.name), userId);
    setSavedExposure(accountExposure);
    setExposure((currentExposure) =>
      exposureTouchedRef.current ? currentExposure : accountExposure,
    );
    setSavedResume(account.resume ?? meta);
  }

  function removeSkill(index: number) {
    const removedSkill = skills[index];
    if (!removedSkill) return;

    dismissedSkillNamesRef.current.add(getSkillKey(removedSkill.name));
    setSkills((currentSkills) =>
      currentSkills.filter((_, currentIndex) => currentIndex !== index),
    );
  }

  function addManualSkill(value: string): boolean {
    const name = value.trim();
    const key = getSkillKey(name);
    if (!key) return false;

    if (skills.some((skill) => getSkillKey(skill.name) === key)) {
      toast.error("That skill is already in your list.");
      return false;
    }

    if (skills.length >= MAX_PROFILE_SKILLS) {
      toast.error("You can save up to 100 skills.");
      return false;
    }

    dismissedSkillNamesRef.current.delete(key);
    setSkills((currentSkills) =>
      mergeSkills(currentSkills, [{ name, source: "manual" }]),
    );
    return true;
  }

  function changeExposure(field: keyof ExposureValues, value: string) {
    exposureTouchedRef.current = true;
    setExposure((currentExposure) => ({
      ...currentExposure,
      [field]: value,
    }));
  }

  async function saveProfile() {
    if (!profileIsDirty || savingProfile || accountLoading) return;

    const skillsToSave = mergeSkills(skills);
    const exposureToSave = toSavedExposure(exposure);

    setSavingProfile(true);
    try {
      const account = await updateAccount(accessToken, {
        skills: skillsToSave,
        exposure: exposureToSave,
      });
      const nextSkills = mergeSkills(account.skills ?? skillsToSave);
      const nextExposure = toExposureValues(account.exposure ?? exposureToSave);

      setSkills(nextSkills);
      setSavedSkills(nextSkills);
      storeSkillNames(nextSkills.map((skill) => skill.name), userId);
      setExposure(nextExposure);
      setSavedExposure(nextExposure);
      exposureTouchedRef.current = false;
      toast.success("Saved to your profile", {
        description: "Your skills and exposure are ready for future recommendations.",
      });
    } catch {
      toast.error("We couldn't save your profile changes. Please try again.");
    } finally {
      setSavingProfile(false);
    }
  }

  return {
    skills,
    setSkills,
    savedSkills,
    exposure,
    savedResume,
    setSavedResume,
    accountLoading,
    savingProfile,
    profileIsDirty,
    getSuggestedSkills,
    addSuggestedSkills,
    applySavedResume,
    removeSkill,
    addManualSkill,
    changeExposure,
    saveProfile,
  };
}

export type ResumeAccount = ReturnType<typeof useResumeAccount>;
