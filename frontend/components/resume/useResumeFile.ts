import { type ChangeEvent, useState } from "react";
import { toast } from "@/lib/toast";
import { RESUME_PDF_INPUT_ID } from "@/components/resume/ResumeInputCard";
import type { ResumeAccount } from "@/components/resume/useResumeAccount";
import { updateAccount } from "@/lib/api";
import { computeAtsScore } from "@/lib/atsScore";
import { extractPdfText, PdfTextExtractionError } from "@/lib/pdfText";
import {
  mergeSkills,
  openResumePdf,
  removeResumePdf,
  uploadResumePdf,
  validateResumePdf,
  type ProfileSkill,
} from "@/lib/savedResume";
import type { ResumeMeta } from "@/lib/types";

// The resume text on the page and the PDF behind it: upload, retry, view,
// replace and remove. `profileTerms` are the search terms for the ATS score.
export function useResumeFile({
  accessToken,
  userId,
  profileTerms,
  resumeAccount,
}: {
  accessToken: string;
  userId: string;
  profileTerms: string[];
  resumeAccount: ResumeAccount;
}) {
  const { skills, savedResume, setSkills, setSavedResume } = resumeAccount;
  const [resumeText, setResumeText] = useState("");
  const [shortPdfExtraction, setShortPdfExtraction] = useState(false);
  const [hasPdfExtraction, setHasPdfExtraction] = useState(false);
  const [readingPdf, setReadingPdf] = useState(false);
  // An uploaded PDF whose details did not save to the account.
  const [pendingResumeSave, setPendingResumeSave] = useState<{ meta: ResumeMeta; skills: ProfileSkill[] } | null>(null);
  const [savingResumeDetails, setSavingResumeDetails] = useState(false);
  const [openingResume, setOpeningResume] = useState(false);
  const [removingResume, setRemovingResume] = useState(false);

  const currentResume = pendingResumeSave?.meta ?? savedResume;

  async function saveResumeDetails(meta: ResumeMeta, nextSkills: ProfileSkill[]) {
    const account = await updateAccount(accessToken, {
      skills: nextSkills,
      resume: meta,
    });
    resumeAccount.applySavedResume(account, meta, nextSkills);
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

  async function uploadPdf(event: ChangeEvent<HTMLInputElement>) {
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
      // `skills` and `savedResume` below are the values from when the upload
      // started, not later edits.
      const extractedText = await extractPdfText(file);
      const suggestedSkills = resumeAccount.getSuggestedSkills(extractedText);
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

  function changeResumeText(value: string) {
    setResumeText(value);
    setShortPdfExtraction(false);
    setHasPdfExtraction(false);
    resumeAccount.addSuggestedSkills(value);
  }

  async function viewResume() {
    if (!currentResume || openingResume || removingResume) return;

    setOpeningResume(true);
    try {
      await openResumePdf(currentResume.path);
    } catch {
      toast.error("We couldn't open your saved resume. Please try again.");
    } finally {
      setOpeningResume(false);
    }
  }

  async function removeResume() {
    if (!currentResume || removingResume || readingPdf || savingResumeDetails) return;

    setRemovingResume(true);
    let fileRemoved = false;
    try {
      await removeResumePdf(currentResume.path);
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

  function replaceResume() {
    if (readingPdf || removingResume || savingResumeDetails) return;

    const input = document.getElementById(RESUME_PDF_INPUT_ID);
    if (input instanceof HTMLInputElement) {
      input.click();
    }
  }

  return {
    resumeText,
    shortPdfExtraction,
    hasPdfExtraction,
    readingPdf,
    currentResume,
    pendingResumeSave,
    savingResumeDetails,
    openingResume,
    removingResume,
    retryResumeSave,
    uploadPdf,
    changeResumeText,
    viewResume,
    removeResume,
    replaceResume,
  };
}
