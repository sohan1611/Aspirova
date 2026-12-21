"use client";

import { ArrowRight, FileSearch, Loader2, RefreshCw, Sparkles } from "lucide-react";
import HoverPrefetchLink from "@/components/HoverPrefetchLink";
import type { FormEvent, RefObject } from "react";
import SaveButton from "@/components/SaveButton";
import { summarizeLocation } from "@/lib/location";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardFooter, CardHeader } from "@/components/ui/card";
import type { MatchItem } from "@/lib/types";

export function ProMatchesSection({
  resumeReady,
  findingMatches,
  matchesUpsell,
  submissionError,
  matches,
  formRef,
  onSubmit,
}: {
  resumeReady: boolean;
  findingMatches: boolean;
  matchesUpsell: boolean;
  submissionError: boolean;
  matches: MatchItem[] | null;
  formRef: RefObject<HTMLFormElement | null>;
  onSubmit: (event: FormEvent<HTMLFormElement>) => void;
}) {
  return (
    <section aria-labelledby="pro-matches-heading" className="grid gap-6">
      <div className="mx-auto flex w-full max-w-3xl flex-col items-start justify-between gap-4 sm:flex-row sm:items-end">
        <div>
          <p className="eyebrow">Resume workspace</p>
          <h2 id="pro-matches-heading" className="mt-2 font-serif text-2xl font-bold text-foreground sm:text-3xl">
            Curated opportunities
          </h2>
          <p className="mt-2 max-w-2xl text-sm leading-6 text-muted-foreground">
            Your free skills and ATS estimate stay yours. Pro adds a ranked shortlist from the same
            resume text.
          </p>
        </div>
        <Badge variant="secondary">
          <Sparkles aria-hidden="true" />
          Pro
        </Badge>
      </div>

      <Card className="w-full min-w-0 border-border shadow-none">
        <CardHeader className="px-5 sm:px-8">
          <p className="eyebrow">The Pro shortlist</p>
          <h3 className="font-serif text-2xl font-bold leading-tight">
            Rank opportunities against your experience
          </h3>
          <CardDescription className="max-w-2xl leading-6">
            When you&apos;re ready, use the current resume text above to find your personalized
            matches.
          </CardDescription>
        </CardHeader>
        <CardContent className="px-5 sm:px-8">
          <form ref={formRef} onSubmit={onSubmit} aria-busy={findingMatches}>
            <Button
              type="submit"
              size="lg"
              disabled={findingMatches || !resumeReady}
              className="w-full sm:w-auto"
            >
              {findingMatches ? (
                <Loader2 className="animate-spin" aria-hidden="true" />
              ) : (
                <FileSearch aria-hidden="true" />
              )}
              {findingMatches ? "Finding matches…" : "Find my matches"}
            </Button>
          </form>
        </CardContent>
      </Card>

      {matchesUpsell ? (
        <UpsellCard />
      ) : (
        <>
          {submissionError && (
            <SubmissionErrorCard
              submitting={findingMatches}
              onRetry={() => {
                if (!findingMatches) formRef.current?.requestSubmit();
              }}
            />
          )}
          {matches !== null && <MatchesList matches={matches} />}
        </>
      )}
    </section>
  );
}

function UpsellCard() {
  return (
    <Card className="mx-auto max-w-2xl border-border text-center shadow-none">
      <CardHeader className="justify-items-center px-5 sm:px-8">
        <div className="mb-1 rounded-xl border border-primary/20 bg-accent p-3">
          <Sparkles className="size-6 text-primary" aria-hidden="true" />
        </div>
        <p className="eyebrow">The Pro shortlist</p>
        <Badge variant="secondary">Pro feature</Badge>
        <h3 className="font-serif text-2xl font-bold leading-tight sm:text-3xl">
          Unlock matches built around your experience
        </h3>
        <CardDescription className="max-w-lg leading-6">
          The free skills and ATS readiness estimate above are yours to keep. Pro adds ranked
          opportunities based on your experience, education, and goals.
        </CardDescription>
      </CardHeader>
      <CardFooter className="justify-center px-5 sm:px-8">
        <Button asChild size="lg">
          <HoverPrefetchLink href="/pricing">View Pro pricing</HoverPrefetchLink>
        </Button>
      </CardFooter>
    </Card>
  );
}

function SubmissionErrorCard({
  submitting,
  onRetry,
}: {
  submitting: boolean;
  onRetry: () => void;
}) {
  return (
    <Card
      className="w-full min-w-0 border-border bg-card shadow-none"
      role="alert"
    >
      <CardHeader className="px-5 sm:px-8">
        <p className="eyebrow">Analysis interrupted</p>
        <h3 className="font-serif text-2xl font-bold leading-tight">
          We couldn&apos;t refresh your matches
        </h3>
        <CardDescription className="max-w-2xl leading-6">
          Your current shortlist is unchanged. Try analyzing the same resume again.
        </CardDescription>
      </CardHeader>
      <CardFooter className="flex-col items-stretch gap-4 px-5 sm:flex-row sm:items-center sm:justify-between sm:px-8">
        <p className="text-xs leading-5 text-muted-foreground">
          Your resume text is still ready in the editor above.
        </p>
        <Button
          type="button"
          onClick={onRetry}
          disabled={submitting}
          className="w-full sm:w-auto"
        >
          {submitting ? (
            <Loader2 className="animate-spin" aria-hidden="true" />
          ) : (
            <RefreshCw aria-hidden="true" />
          )}
          {submitting ? "Trying again…" : "Try again"}
        </Button>
      </CardFooter>
    </Card>
  );
}

function MatchesList({ matches }: { matches: MatchItem[] }) {
  return (
    <section aria-labelledby="matches-heading">
      <div className="flex flex-col items-start justify-between gap-4 sm:flex-row sm:items-end">
        <div>
          <p className="eyebrow">Curated shortlist</p>
          <h2 id="matches-heading" className="mt-2 font-serif text-2xl font-bold text-foreground sm:text-3xl">
            Matches for you
          </h2>
          <p className="mt-2 max-w-2xl text-sm leading-6 text-muted-foreground">
            Ranked from the experience and skills in your latest resume.
          </p>
        </div>
        {matches.length > 0 && (
          <Badge variant="outline" className="tnum border-primary/25 bg-primary/10 text-primary">
            {matches.length} {matches.length === 1 ? "match" : "matches"}
          </Badge>
        )}
      </div>

      {matches.length === 0 ? (
        <Card className="mt-6 border-primary/20 text-center shadow-none">
          <CardHeader className="justify-items-center px-5 sm:px-8">
            <div className="mb-1 rounded-xl border border-border bg-secondary/50 p-3">
              <FileSearch className="size-6 text-primary" aria-hidden="true" />
            </div>
            <p className="eyebrow">Catalog watch</p>
            <h3 className="font-serif text-2xl font-bold leading-tight">
              No strong matches yet
            </h3>
            <CardDescription className="max-w-lg leading-6">
              We&apos;re still enriching opportunities. Check back as the catalog grows.
            </CardDescription>
          </CardHeader>
          <CardFooter className="justify-center px-5 sm:px-8">
            <Button asChild variant="outline">
              <a href="#resume-workspace">Refine your resume</a>
            </Button>
          </CardFooter>
        </Card>
      ) : (

        <ol className="mt-6 grid gap-4">
          {matches.map((match, index) => (
            <li key={match.opportunity.slug} className={`min-w-0 rounded-lg border border-border border-l-4 bg-card p-5 sm:p-6 ${match.score >= 0.85 ? "border-l-success" : "border-l-primary/40"}`}>
              <div className="flex min-w-0 flex-col gap-5 sm:flex-row sm:items-center sm:justify-between">
                <div className="min-w-0 flex-1">
                  <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
                    <span className="text-xs font-medium text-muted-foreground">Rank {String(index + 1).padStart(2, "0")}</span>
                    <Badge variant="outline" className={`tnum ${match.score >= 0.85 ? "border-success/25 bg-success/10 text-success" : "border-primary/25 bg-accent text-accent-foreground"}`}>{Math.round(match.score * 100)}% fit</Badge>
                  </div>
                  <h3 className="font-serif text-2xl font-bold">
                    <HoverPrefetchLink href={`/opportunity/${match.opportunity.slug}`} className="inline-flex min-h-11 items-center break-words hover:text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">{match.opportunity.title}</HoverPrefetchLink>
                  </h3>
                  <p className="mt-1 break-words text-sm text-muted-foreground">{[match.opportunity.company?.name, summarizeLocation(match.opportunity.location).short].filter(Boolean).join(" · ")}</p>
                </div>
                <div className="flex shrink-0 items-center gap-3 sm:flex-col sm:items-stretch">
                  <Button asChild className="min-h-11"><HoverPrefetchLink href={`/opportunity/${match.opportunity.slug}`}>View<ArrowRight className="size-4" aria-hidden="true" /></HoverPrefetchLink></Button>
                  <SaveButton slug={match.opportunity.slug} title={match.opportunity.title} className="min-h-11 min-w-11 sm:w-full" />
                </div>
              </div>
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}
