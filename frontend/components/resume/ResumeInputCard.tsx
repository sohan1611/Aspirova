"use client";

import { Loader2 } from "lucide-react";
import type { ChangeEvent } from "react";
import { Card, CardContent, CardDescription, CardHeader } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";

export const RESUME_PDF_INPUT_ID = "resume-pdf";

export function ResumeInputCard({
  hasSavedResume,
  resumeText,
  readingPdf,
  removingResume,
  shortPdfExtraction,
  onPdfChange,
  onResumeTextChange,
}: {
  hasSavedResume: boolean;
  resumeText: string;
  readingPdf: boolean;
  removingResume: boolean;
  shortPdfExtraction: boolean;
  onPdfChange: (event: ChangeEvent<HTMLInputElement>) => void;
  onResumeTextChange: (value: string) => void;
}) {
  return (
    <Card
      id="resume-workspace"
      className="w-full min-w-0 scroll-mt-24 border-border bg-card shadow-none"
    >
      <CardHeader className="px-5 sm:px-8">
        <p className="eyebrow">Your experience</p>
        <h2 className="font-serif text-2xl font-bold leading-tight">
          {hasSavedResume ? "Replace or quick-check your resume" : "Start with your resume"}
        </h2>
        <CardDescription className="max-w-2xl leading-6">
          Upload your resume PDF. It&apos;s stored privately in your account, only you can view
          it, and uploading another PDF replaces it. We read the text in your browser to
          estimate your skills and ATS readiness.
        </CardDescription>
      </CardHeader>
      <CardContent className="grid gap-6 px-5 sm:px-8">
        <div className="grid gap-2.5">
          <Label className="eyebrow" htmlFor={RESUME_PDF_INPUT_ID}>
            {hasSavedResume ? "Upload a replacement PDF" : "Upload a PDF"}
          </Label>
          <div className="rounded-lg border border-dashed border-primary/30 bg-primary/5 p-3">
            <Input
              id={RESUME_PDF_INPUT_ID}
              name="resume_pdf"
              type="file"
              accept="application/pdf,.pdf"
              onChange={onPdfChange}
              disabled={readingPdf || removingResume}
              aria-describedby="resume-pdf-help"
              className="cursor-pointer bg-background/70"
            />
            <p id="resume-pdf-help" className="mt-2 text-xs leading-5 text-muted-foreground">
              Stored privately in your account at up to 5 MB. Uploading a new PDF replaces the
              saved file.
            </p>
          </div>
          {readingPdf && (
            <p className="flex items-center gap-2 text-sm text-muted-foreground" role="status">
              <Loader2 className="size-4 animate-spin" aria-hidden="true" />
              Reading and saving your PDF...
            </p>
          )}
          {shortPdfExtraction && (
            <p className="text-sm leading-6 text-primary" role="status">
              We couldn&apos;t read much text — this looks like a scanned/image PDF. Paste your
              resume text below instead.
            </p>
          )}
        </div>

        <div className="flex items-center gap-3" aria-hidden="true">
          <div className="h-px flex-1 bg-border" />
          <span className="eyebrow text-muted-foreground">or paste text</span>
          <div className="h-px flex-1 bg-border" />
        </div>

        <div className="grid gap-2.5">
          <Label className="eyebrow" htmlFor="resume-text">
            Resume text
          </Label>
          <Textarea
            id="resume-text"
            name="resume_text"
            rows={12}
            value={resumeText}
            onChange={(event) => onResumeTextChange(event.target.value)}
            placeholder="Paste your education, experience, projects, and skills here…"
            aria-describedby="resume-text-help"
            className="min-h-72 bg-background/60 px-4 py-3 leading-6 shadow-soft"
          />
          <p id="resume-text-help" className="text-xs leading-5 text-muted-foreground">
            Ephemeral quick check: pasted text updates the estimate and suggestions in this
            browser only. It does not upload a PDF or replace your saved resume.
          </p>
        </div>
      </CardContent>
    </Card>
  );
}
