"use client";

// The /resume page. Signed out, it shows SignedOutCard. Signed in,
// SignedInResumeWorkspace joins useResumeAccount (skills, exposure, saved
// resume) and useResumeFile (resume text and PDF), and the cards in
// components/resume/ render them.

import { User } from "lucide-react";
import { useMemo } from "react";
import ProfileOpportunities from "@/components/ProfileOpportunities";
import { Button } from "@/components/ui/button";
import { AI_FEATURES_ENABLED } from "@/lib/aiFeatures";
import { computeAtsScore } from "@/lib/atsScore";
import { useFieldProfile } from "@/lib/fieldProfile";
import { expandToSearchTerms } from "@/lib/taxonomy";
import { useSession } from "@/lib/useSession";
import { SignedOutCard } from "@/components/resume/SignedOutCard";
import { ResumeInputCard } from "@/components/resume/ResumeInputCard";
import { SavedResumeCard } from "@/components/resume/SavedResumeCard";
import { SkillsExposureCard } from "@/components/resume/SkillsExposureCard";
import { AtsScoreCard } from "@/components/resume/AtsScoreCard";
import { ProfileSignals } from "@/components/resume/ProfileSignals";
import { ProMatchesSection } from "@/components/resume/ProMatchesSection";
import { useResumeAccount } from "@/components/resume/useResumeAccount";
import { useResumeFile } from "@/components/resume/useResumeFile";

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
  const profileTerms = useMemo(() => expandToSearchTerms(profile), [profile]);
  const resumeAccount = useResumeAccount(accessToken, userId);
  const { savedResume, savedSkills, accountLoading } = resumeAccount;
  const resumeFile = useResumeFile({ accessToken, userId, profileTerms, resumeAccount });
  const { resumeText, currentResume, readingPdf, savingResumeDetails, removingResume } = resumeFile;

  const hasResumeAnalysis = Boolean(resumeText.trim()) || resumeFile.hasPdfExtraction;
  const atsResult = useMemo(
    () =>
      hasResumeAnalysis
        ? computeAtsScore(resumeText, profileTerms)
        : null,
    [hasResumeAnalysis, profileTerms, resumeText],
  );
  const displayedAtsResult = atsResult ?? savedResume?.ats ?? null;

  return (
    <div className="grid min-w-0 items-start gap-6 [overflow-wrap:anywhere] [&_button]:min-h-11 [&_input]:min-h-11 lg:grid-cols-[360px_minmax(0,1fr)]">
      <section aria-label="Free resume workspace" className="grid min-w-0 gap-6">
        {resumeFile.pendingResumeSave && (
          <div role="alert" className="grid gap-3 rounded-lg border border-warning/40 bg-warning/5 p-4 text-sm">
            <p>Your new PDF is stored, but its details didn&apos;t save, so your ATS estimate may be out of date.</p>
            <Button type="button" variant="outline" className="w-fit" disabled={savingResumeDetails || readingPdf || removingResume} onClick={() => void resumeFile.retryResumeSave()}>
              {savingResumeDetails ? "Saving…" : "Try again"}
            </Button>
          </div>
        )}
        <section className="min-w-0 rounded-lg border border-border bg-card p-5" aria-labelledby="profile-context-heading">
          <h2 id="profile-context-heading" className="mb-5 flex items-center gap-2 text-xs font-semibold uppercase tracking-wide text-muted-foreground"><User className="size-4" aria-hidden="true" />Profile context</h2>
          {currentResume && (
            <SavedResumeCard
              resume={currentResume}
              openingResume={resumeFile.openingResume}
              replacingResume={readingPdf || savingResumeDetails}
              removingResume={removingResume}
              onViewResume={resumeFile.viewResume}
              onReplaceResume={resumeFile.replaceResume}
              onRemoveResume={resumeFile.removeResume}
            />
          )}

          {displayedAtsResult && (
            <SkillsExposureCard
              skills={resumeAccount.skills}
              streamKey={profile.stream}
              exposure={resumeAccount.exposure}
              accountLoading={accountLoading}
              savingProfile={resumeAccount.savingProfile}
              profileIsDirty={resumeAccount.profileIsDirty}
              onAddManualSkill={resumeAccount.addManualSkill}
              onRemoveSkill={resumeAccount.removeSkill}
              onExposureChange={resumeAccount.changeExposure}
              onSaveProfile={resumeAccount.saveProfile}
            />
          )}
        </section>

        <ResumeInputCard
          hasSavedResume={Boolean(savedResume)}
          resumeText={resumeText}
          readingPdf={readingPdf || savingResumeDetails}
          removingResume={removingResume}
          shortPdfExtraction={resumeFile.shortPdfExtraction}
          onPdfChange={resumeFile.uploadPdf}
          onResumeTextChange={resumeFile.changeResumeText}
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
          <ProMatchesSection resumeText={resumeText} accessToken={accessToken} />
        )}
      </div>
    </div>
  );
}
