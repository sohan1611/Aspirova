"use client";

import dynamic from "next/dynamic";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";

const ReportIssueForm = dynamic(() => import("@/components/ReportIssueForm"), {
  loading: () => <p role="status" className="text-sm text-muted-foreground">Loading report form...</p>,
});

export default function ReportIssueDialog({ opportunitySlug }: { opportunitySlug?: string }) {
  return (
    <Dialog>
      <DialogTrigger asChild>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          className="text-xs text-muted-foreground hover:text-foreground"
        >
          Report an issue
        </Button>
      </DialogTrigger>
      <DialogContent className="max-h-[calc(100vh-2rem)] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>Report an issue</DialogTitle>
          <DialogDescription>
            Found a dead link or something inaccurate? Your report goes straight to the founder.
          </DialogDescription>
        </DialogHeader>
        <ReportIssueForm opportunitySlug={opportunitySlug} />
      </DialogContent>
    </Dialog>
  );
}
