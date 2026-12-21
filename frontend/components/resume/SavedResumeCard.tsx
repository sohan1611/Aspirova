"use client";

import { FileText, ExternalLink, Loader2, RefreshCw, Trash2 } from "lucide-react";
import { useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardDescription, CardFooter, CardHeader } from "@/components/ui/card";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { formatSavedResumeUploadedAt } from "@/lib/savedResume";
import type { ResumeMeta } from "@/lib/types";

export function SavedResumeCard({
  resume,
  openingResume,
  replacingResume,
  removingResume,
  onViewResume,
  onReplaceResume,
  onRemoveResume,
}: {
  resume: ResumeMeta;
  openingResume: boolean;
  replacingResume: boolean;
  removingResume: boolean;
  onViewResume: () => void;
  onReplaceResume: () => void;
  onRemoveResume: () => void;
}) {
  const [removeDialogOpen, setRemoveDialogOpen] = useState(false);

  return (
    <Card className="min-w-0 gap-4 rounded-none border-0 bg-card py-0 shadow-none">
      <CardHeader className="px-0">
        <p className="eyebrow">Your saved resume</p>
        <div className="flex min-w-0 items-start gap-3">
          <div className="flex size-10 shrink-0 items-center justify-center rounded-md bg-destructive/10 text-destructive"><FileText className="size-5" aria-hidden="true" /></div>
          <div className="flex min-w-0 flex-col gap-3">
            <div className="min-w-0">
              <h3 className="break-words font-serif text-lg font-bold leading-tight">
                {resume.filename}
              </h3>
              <CardDescription className="mt-2 leading-6">
                {formatSavedResumeUploadedAt(resume.uploaded_at)}. Stored privately in your
                account and replaced when you upload a new PDF.
              </CardDescription>
            </div>
            <div className="flex min-w-0 max-w-full items-center gap-1.5">
              <Badge
                variant="outline"
                className="tnum max-w-full whitespace-normal border-primary/25 bg-accent text-accent-foreground"
              >
                {resume.ats.score}/100 ATS readiness estimate
              </Badge>
            </div>
          </div>
        </div>
      </CardHeader>
      <CardFooter className="flex-col items-stretch gap-2 px-0">
        <Button
          type="button"
          variant="outline"
          onClick={onViewResume}
          disabled={openingResume || removingResume}
          className="min-h-11 w-full"
        >
          {openingResume ? (
            <Loader2 className="animate-spin" aria-hidden="true" />
          ) : (
            <ExternalLink aria-hidden="true" />
          )}
          {openingResume ? "Opening..." : "View resume"}
        </Button>
        <Button
          type="button"
          variant="secondary"
          onClick={onReplaceResume}
          disabled={replacingResume || removingResume}
          className="min-h-11 w-full"
        >
          {replacingResume ? (
            <Loader2 className="animate-spin" aria-hidden="true" />
          ) : (
            <RefreshCw aria-hidden="true" />
          )}
          {replacingResume ? "Replacing..." : "Replace resume"}
        </Button>
        <Dialog
          open={removeDialogOpen}
          onOpenChange={(open) => {
            if (!removingResume) setRemoveDialogOpen(open);
          }}
        >
          <DialogTrigger asChild>
            <Button
              type="button"
              variant="outline"
              disabled={removingResume || replacingResume}
              className="min-h-11 w-full"
            >
              {removingResume ? (
                <Loader2 className="animate-spin" aria-hidden="true" />
              ) : (
                <Trash2 aria-hidden="true" />
              )}
              {removingResume ? "Removing..." : "Remove"}
            </Button>
          </DialogTrigger>
          <DialogContent>
            <DialogHeader>
              <DialogTitle>Remove your resume?</DialogTitle>
              <DialogDescription>
                This deletes the saved PDF and your resume check score. The skills
                you&apos;ve kept stay on your account.
              </DialogDescription>
            </DialogHeader>
            <DialogFooter>
              <DialogClose asChild>
                <Button type="button" variant="outline" disabled={removingResume}>
                  Cancel
                </Button>
              </DialogClose>
              <Button
                type="button"
                variant="destructive"
                onClick={onRemoveResume}
                disabled={removingResume || replacingResume}
              >
                {removingResume && (
                  <Loader2 className="animate-spin" aria-hidden="true" />
                )}
                {removingResume ? "Removing..." : "Remove"}
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      </CardFooter>
    </Card>
  );
}
