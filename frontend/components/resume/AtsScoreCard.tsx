"use client";

import { AlertTriangle, CheckCircle2, XCircle } from "lucide-react";
import ScoreRing from "@/components/ScoreRing";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import type { AtsResult } from "@/lib/atsScore";

function getAtsStatusLabel(status: "pass" | "partial" | "fail"): string {
  if (status === "pass") return "Pass";
  if (status === "partial") return "Partial";
  return "Needs work";
}

function getAtsStatusClassName(status: "pass" | "partial" | "fail"): string {
  if (status === "pass") {
    return "border-primary/25 bg-primary/10 text-primary";
  }

  if (status === "partial") {
    return "border-primary/25 bg-accent text-accent-foreground";
  }

  return "border-border bg-secondary/70 text-muted-foreground";
}

function AtsStatusIcon({ status }: { status: "pass" | "partial" | "fail" }) {
  if (status === "pass") {
    return <CheckCircle2 className="size-4 shrink-0 text-success" aria-hidden="true" />;
  }

  if (status === "partial") {
    return <AlertTriangle className="size-4 shrink-0 text-warning" aria-hidden="true" />;
  }

  return <XCircle className="size-4 shrink-0 text-destructive" aria-hidden="true" />;
}

function AtsChecksList({ result }: { result: AtsResult }) {
  const checks = Array.isArray(result.checks) ? result.checks : [];

  return (
    <div className="grid gap-4">
      <div>
        <p className="eyebrow">ATS readiness estimate breakdown</p>
        <p className="mt-1 text-sm leading-5 text-muted-foreground">
          Each check is a suggestion based on the text currently in your resume.
        </p>
      </div>
      {checks.length > 0 ? (
        <ul className="grid gap-3">
          {checks.map((check) => (
            <li
              key={check.id}
              className="border-b border-border pb-3 last:border-b-0 last:pb-0"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="flex min-w-0 items-center gap-2 text-sm font-medium text-foreground">
                  <AtsStatusIcon status={check.status} />
                  <span>{check.label}</span>
                </span>
                <span className="flex items-center gap-2">
                  <Badge variant="outline" className={getAtsStatusClassName(check.status)}>
                    {getAtsStatusLabel(check.status)}
                  </Badge>
                  <span className="text-xs font-medium text-muted-foreground">
                    {check.points}/{check.maxPoints} pts
                  </span>
                </span>
              </div>
              {check.status !== "pass" && check.tip && (
                <p className="mt-2 text-xs leading-5 text-muted-foreground">{check.tip}</p>
              )}
            </li>
          ))}
        </ul>
      ) : (
        <p className="text-sm leading-5 text-muted-foreground">
          No breakdown was saved for this resume.
        </p>
      )}
    </div>
  );
}

export function AtsScoreCard({ result }: { result: AtsResult }) {
  return (
    <Card className="h-full border-border bg-card shadow-none">
      <CardHeader className="px-5 sm:px-6">
        <p className="eyebrow">Free ATS estimate</p>
        <h2 className="font-serif text-2xl font-bold leading-tight">ATS readiness estimate</h2>
      </CardHeader>
      <CardContent className="grid gap-5 px-5 sm:px-6">
        <ScoreRing score={result.score} />
        <p className="text-center text-sm leading-6 text-muted-foreground">Checks formatting and content signals, not your odds of being hired.</p>
        <details className="border-t border-border pt-3">
          <summary className="min-h-11 cursor-pointer content-center text-sm font-medium text-primary">See the checks</summary>
          <div className="mt-3"><AtsChecksList result={result} /></div>
        </details>

        <p className="text-xs leading-5 text-muted-foreground">
          This score is an estimate for improving your resume, not a guarantee of ATS or hiring
          outcomes.
        </p>
      </CardContent>
    </Card>
  );
}
