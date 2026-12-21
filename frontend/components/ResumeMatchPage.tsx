"use client";

// The /resume page. Signed out, it shows SignedOutCard. Signed in,
// SignedInResumeWorkspace owns all state (account, resume text, skills,
// exposure, matches) and the cards in components/resume/ render it.

import { User } from "lucide-react";
import { type ChangeEvent, type FormEvent, useEffect, useMemo, useRef, useState } from "react";
import { toast } from "@/lib/toast";
import ProfileOpportunities from "@/components/ProfileOpportunities";
import { Button } from "@/components/ui/button";
import { AI_FEATURES_ENABLED } from "@/lib/aiFeatures";
import {
  getAccount,
  getResumeMatches,
  isProFeatureRequiredError,
  updateAccount,
  uploadResume,
} from "@/lib/api";
import { computeAtsScore } from "@/lib/atsScore";
import { useFieldProfile } from "@/lib/fieldProfile";
import { extractPdfText, PdfTextExtractionError } from "@/lib/pdfText";
import { storeSkillNames } from "@/lib/personalizationSkills";
import { extractSkills } from "@/lib/resumeSkills";
import {
  getSkillKey,
  MAX_PROFILE_SKILLS,
  mergeSkills,
  openResumePdf,
  removeResumePdf,
  uploadResumePdf,
  validateResumePdf,
  type ProfileSkill,
} from "@/lib/savedResume";
import { expandToSearchTerms } from "@/lib/taxonomy";
import type { MatchItem, ResumeMeta } from "@/lib/types";
import { useSession } from "@/lib/useSession";
import { SignedOutCard } from "@/components/resume/SignedOutCard";
import {
  EMPTY_EXPOSURE,
  type ExposureValues,
  areExposuresEqual,
  toExposureValues,
  toSavedExposure,
} from "@/components/resume/exposure";
import { RESUME_PDF_INPUT_ID, ResumeInputCard } from "@/components/resume/ResumeInputCard";
import { SavedResumeCard } from "@/components/resume/SavedResumeCard";
import { SkillsExposureCard } from "@/components/resume/SkillsExposureCard";
import { AtsScoreCard } from "@/components/resume/AtsScoreCard";
import { ProfileSignals } from "@/components/resume/ProfileSignals";
import { ProMatchesSection } from "@/components/resume/ProMatchesSection";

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

export default function ResumeMatchPage() {
  const session = useSession();

  return (
    <main className="mx-auto w-full max-w-7xl px-4 py-10 sm:px-6 sm:py-14 lg:px-8">
      <header className="max-w-3xl">
        <p className="eyebrow">Your resume</p>
        <h1 className="mt-4 font-serif text-4xl font-bold text-foreground sm:text-5xl">
          Matches
        </h1>
        <p className="mt-3 max-w-2xl text-sm leading-6 text-muted-foreground sm:text-base">
          Your resume, your skills, and the opportunities that fit them.
        </p>
      </header>

      <div className="mt-10 sm:mt-12">
        {!session ? (
          <SignedOutCard />
        ) : (
          <SignedInResumeWorkspace
            key={session.user.id}
            accessToken={session.access_token}
            userId={session.user.id}
          />
        )}
      </div>
    </main>
  );
}

function SignedInResumeWorkspace({
  accessToken,
  userId,
}: {
  accessToken: string;
  userId: string;
}) {
  const { profile, hydrated: profileHydrated } = useFieldProfile();
  const [resumeText, setResumeText] = useState("");
  const [readingPdf, setReadingPdf] = useState(false);
  const [shortPdfExtraction, setShortPdfExtraction] = useState(false);
  const [hasPdfExtraction, setHasPdfExtraction] = useState(false);
  const [skills, setSkills] = useState<ProfileSkill[]>([]);
  const [savedSkills, setSavedSkills] = useState<ProfileSkill[]>([]);
  const [exposure, setExposure] = useState<ExposureValues>(EMPTY_EXPOSURE);
  const [savedExposure, setSavedExposure] = useState<ExposureValues>(EMPTY_EXPOSURE);
  const [savedResume, setSavedResume] = useState<ResumeMeta | null>(null);
  const [pendingResumeSave, setPendingResumeSave] = useState<{ meta: ResumeMeta; skills: ProfileSkill[] } | null>(null);
  const [savingResumeDetails, setSavingResumeDetails] = useState(false);
  const [accountLoading, setAccountLoading] = useState(true);
  const [savingProfile, setSavingProfile] = useState(false);
  const [openingResume, setOpeningResume] = useState(false);
  const [removingResume, setRemovingResume] = useState(false);
  const [matches, setMatches] = useState<MatchItem[] | null>(null);
  const [matchesUpsell, setMatchesUpsell] = useState(false);
  const [submissionError, setSubmissionError] = useState(false);
  const [findingMatches, setFindingMatches] = useState(false);
  const matchFormRef = useRef<HTMLFormElement>(null);
  const exposureTouchedRef = useRef(false);
  const dismissedSkillNamesRef = useRef(new Set<string>());

  const profileTerms = useMemo(() => expandToSearchTerms(profile), [profile]);
  const hasResumeAnalysis = Boolean(resumeText.trim()) || hasPdfExtraction;
  const atsResult = useMemo(
    () =>
      hasResumeAnalysis
        ? computeAtsScore(resumeText, profileTerms)
        : null,
    [hasResumeAnalysis, profileTerms, resumeText],
  );
  const displayedAtsResult = atsResult ?? savedResume?.ats ?? null;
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

  function getSuggestedResumeSkills(text: string): ProfileSkill[] {
    return extractSkills(text).filter(
      (skill) => !dismissedSkillNamesRef.current.has(getSkillKey(skill.name)),
    );
  }

  function seedResumeSkills(text: string) {
    const suggestedSkills = getSuggestedResumeSkills(text);

    if (suggestedSkills.length === 0) return;

    setSkills((currentSkills) => mergeSkills(currentSkills, suggestedSkills));
  }

  async function saveResumeDetails(meta: ResumeMeta, nextSkills: ProfileSkill[]) {
    const account = await updateAccount(accessToken, {
      skills: nextSkills,
      resume: meta,
    });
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
    setPendingResumeSave(null);
  }

  async function retryResumeSave() {
    if (!pendingResumeSave || savingResumeDetails || readingPdf || removingResume) return;
    setSavingResumeDetails(true);
    try {
      await saveResumeDetails(pendingResumeSave.meta, pendingResumeSave.skills);
      toast.success("Resume saved");
    } catch {
      toast.error("We couldn't save your resume details. Please try again.");
    } finally {
      setSavingResumeDetails(false);
    }
  }

  async function handlePdfChange(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file || readingPdf || removingResume || savingResumeDetails) return;

    const validationError = await validateResumePdf(file);
    if (validationError === "Choose a PDF resume to continue.") {
      toast.error(validationError);
      return;
    }

    // Preserve the extraction reset after the PDF signature check, even for an
    // oversized file or a filename that is too long.
    setShortPdfExtraction(false);
    setHasPdfExtraction(false);
    if (validationError) {
      toast.error(validationError);
      return;
    }

    setReadingPdf(true);
    let uploaded = false;
    let uploadedMeta: ResumeMeta | null = null;
    let uploadedSkills: ProfileSkill[] = [];
    try {
      const extractedText = await extractPdfText(file);
      const suggestedSkills = getSuggestedResumeSkills(extractedText);
      const nextSkills = mergeSkills(skills, suggestedSkills);
      const nextAtsResult = computeAtsScore(extractedText, profileTerms);

      setResumeText(extractedText);
      setShortPdfExtraction(extractedText.trim().length < 50);
      setHasPdfExtraction(true);
      setSkills(nextSkills);

      const resumePath = await uploadResumePdf(userId, file);
      uploaded = true;

      const resumeMeta: ResumeMeta = {
        path: resumePath,
        filename: file.name,
        uploaded_at: new Date().toISOString(),
        ats: nextAtsResult,
      };
      uploadedMeta = resumeMeta;
      uploadedSkills = nextSkills;
      await saveResumeDetails(resumeMeta, nextSkills);
      toast.success("Resume saved", {
        description: "Your private PDF, skills, and ATS estimate were updated.",
      });
    } catch (error: unknown) {
      if (error instanceof PdfTextExtractionError) {
        toast.error("We couldn't read text from that PDF.", {
          description: "Try a text-based PDF or paste your resume text instead.",
        });
      } else if (uploaded && uploadedMeta) {
        let removed = false;
        if (!savedResume) {
          try {
            await removeResumePdf(uploadedMeta.path);
            removed = true;
          } catch {
            // Keep a retry path if cleanup could not be confirmed.
          }
        }
        if (removed) {
          setPendingResumeSave(null);
          toast.error("We couldn't save your resume, so we didn't keep the file. Please try again.");
        } else {
          setPendingResumeSave({ meta: uploadedMeta, skills: uploadedSkills });
        }
      } else {
        toast.error("We couldn't store your resume PDF.", {
          description: "No resume metadata was saved. Try again in a moment.",
        });
      }
    } finally {
      setReadingPdf(false);
    }
  }

  function handleResumeTextChange(value: string) {
    setResumeText(value);
    setShortPdfExtraction(false);
    setHasPdfExtraction(false);
    seedResumeSkills(value);
  }

  function handleRemoveSkill(index: number) {
    const removedSkill = skills[index];
    if (!removedSkill) return;

    dismissedSkillNamesRef.current.add(getSkillKey(removedSkill.name));
    setSkills((currentSkills) =>
      currentSkills.filter((_, currentIndex) => currentIndex !== index),
    );
  }

  function handleAddManualSkill(value: string): boolean {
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

  function handleExposureChange(field: keyof ExposureValues, value: string) {
    exposureTouchedRef.current = true;
    setExposure((currentExposure) => ({
      ...currentExposure,
      [field]: value,
    }));
  }

  async function handleSaveProfile() {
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

  async function handleViewSavedResume() {
    const resumeToView = pendingResumeSave?.meta ?? savedResume;
    if (!resumeToView || openingResume || removingResume) return;

    setOpeningResume(true);
    try {
      await openResumePdf(resumeToView.path);
    } catch {
      toast.error("We couldn't open your saved resume. Please try again.");
    } finally {
      setOpeningResume(false);
    }
  }

  async function handleRemoveSavedResume() {
    const resumeToRemove = pendingResumeSave?.meta ?? savedResume;
    if (!resumeToRemove || removingResume || readingPdf || savingResumeDetails) return;

    setRemovingResume(true);
    let fileRemoved = false;
    try {
      await removeResumePdf(resumeToRemove.path);
      fileRemoved = true;
      setPendingResumeSave(null);

      await updateAccount(accessToken, { resume: null });

      setSavedResume(null);
      setResumeText("");
      setShortPdfExtraction(false);
      setHasPdfExtraction(false);
      toast.success("Your resume has been removed.");
    } catch {
      toast.error(
        fileRemoved
          ? "Your file was removed, but we couldn't update your account. Please refresh."
          : "We couldn't remove your resume. Please try again.",
      );
    } finally {
      setRemovingResume(false);
    }
  }

  function handleReplaceSavedResume() {
    if (readingPdf || removingResume || savingResumeDetails) return;

    const input = document.getElementById(RESUME_PDF_INPUT_ID);
    if (input instanceof HTMLInputElement) {
      input.click();
    }
  }

  async function handleFindMatches(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();

    const normalizedResume = resumeText.trim();
    if (!normalizedResume) {
      toast.error("Upload or paste your resume before finding matches.");
      return;
    }

    setSubmissionError(false);
    setMatchesUpsell(false);
    setFindingMatches(true);
    try {
      const { version } = await uploadResume(normalizedResume, accessToken);
      toast.success("Resume updated", {
        description: "Version " + version + " is now powering your matches.",
      });

      const items = await getResumeMatches(accessToken);
      setMatches(items);
      setSubmissionError(false);
    } catch (error: unknown) {
      if (isProFeatureRequiredError(error)) {
        setMatchesUpsell(true);
        setMatches(null);
        setSubmissionError(false);
      } else {
        setSubmissionError(true);
        toast.error("We couldn't update your matches. Please try again.");
      }
    } finally {
      setFindingMatches(false);
    }
  }

  return (
    <div className="grid min-w-0 items-start gap-6 [overflow-wrap:anywhere] [&_button]:min-h-11 [&_input]:min-h-11 lg:grid-cols-[360px_minmax(0,1fr)]">
      <section aria-label="Free resume workspace" className="grid min-w-0 gap-6">
        {pendingResumeSave && (
          <div role="alert" className="grid gap-3 rounded-lg border border-warning/40 bg-warning/5 p-4 text-sm">
            <p>Your new PDF is stored, but its details didn&apos;t save, so your ATS estimate may be out of date.</p>
            <Button type="button" variant="outline" className="w-fit" disabled={savingResumeDetails || readingPdf || removingResume} onClick={() => void retryResumeSave()}>
              {savingResumeDetails ? "Saving…" : "Try again"}
            </Button>
          </div>
        )}
        <section className="min-w-0 rounded-lg border border-border bg-card p-5" aria-labelledby="profile-context-heading">
          <h2 id="profile-context-heading" className="mb-5 flex items-center gap-2 text-xs font-semibold uppercase tracking-wide text-muted-foreground"><User className="size-4" aria-hidden="true" />Profile context</h2>
          {(savedResume || pendingResumeSave) && (
            <SavedResumeCard
              resume={(pendingResumeSave?.meta ?? savedResume)!}
              openingResume={openingResume}
              replacingResume={readingPdf || savingResumeDetails}
              removingResume={removingResume}
              onViewResume={handleViewSavedResume}
              onReplaceResume={handleReplaceSavedResume}
              onRemoveResume={handleRemoveSavedResume}
            />
          )}

          {displayedAtsResult && (
            <SkillsExposureCard
              skills={skills}
              streamKey={profile.stream}
              exposure={exposure}
              accountLoading={accountLoading}
              savingProfile={savingProfile}
              profileIsDirty={profileIsDirty}
              onAddManualSkill={handleAddManualSkill}
              onRemoveSkill={handleRemoveSkill}
              onExposureChange={handleExposureChange}
              onSaveProfile={handleSaveProfile}
            />
          )}
        </section>

        <ResumeInputCard
          hasSavedResume={Boolean(savedResume)}
          resumeText={resumeText}
          readingPdf={readingPdf || savingResumeDetails}
          removingResume={removingResume}
          shortPdfExtraction={shortPdfExtraction}
          onPdfChange={handlePdfChange}
          onResumeTextChange={handleResumeTextChange}
        />

        {displayedAtsResult && <AtsScoreCard result={displayedAtsResult} />}

      </section>

      <div className="grid min-w-0 gap-8">
        <ProfileSignals profile={profile} />
        {!AI_FEATURES_ENABLED && (
          <ProfileOpportunities
            profile={profile}
            skillNames={savedSkills.map((skill) => skill.name)}
            accountLoading={accountLoading || !profileHydrated}
          />
        )}
        {AI_FEATURES_ENABLED && (
          <ProMatchesSection
            resumeReady={Boolean(resumeText.trim())}
            findingMatches={findingMatches}
            matchesUpsell={matchesUpsell}
            submissionError={submissionError}
            matches={matches}
            formRef={matchFormRef}
            onSubmit={handleFindMatches}
          />
        )}
      </div>
    </div>
  );
}
