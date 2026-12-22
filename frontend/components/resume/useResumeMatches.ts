import { type FormEvent, useState } from "react";
import { toast } from "@/lib/toast";
import { getResumeMatches, isProFeatureRequiredError, uploadResume } from "@/lib/api";
import type { MatchItem } from "@/lib/types";

// Sends the resume text on the page, then loads the ranked matches for it.
export function useResumeMatches(resumeText: string, accessToken: string) {
  const [matches, setMatches] = useState<MatchItem[] | null>(null);
  const [matchesUpsell, setMatchesUpsell] = useState(false);
  const [submissionError, setSubmissionError] = useState(false);
  const [findingMatches, setFindingMatches] = useState(false);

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

  return { matches, matchesUpsell, submissionError, findingMatches, handleFindMatches };
}
