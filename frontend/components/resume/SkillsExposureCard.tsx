"use client";

import { ChevronDown, Loader2, Search, Sparkles, X } from "lucide-react";
import { useId, useMemo, useRef, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardFooter, CardHeader } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Textarea } from "@/components/ui/textarea";
import { getSkillKey, type ProfileSkill } from "@/lib/savedResume";
import { catalogSkills } from "@/lib/skillsCatalog";
import { cn } from "@/lib/utils";
import type { ExposureValues } from "@/components/resume/exposure";

export function SkillsExposureCard({
  skills,
  streamKey,
  exposure,
  accountLoading,
  savingProfile,
  profileIsDirty,
  onAddManualSkill,
  onRemoveSkill,
  onExposureChange,
  onSaveProfile,
}: {
  skills: ProfileSkill[];
  streamKey: string | null;
  exposure: ExposureValues;
  accountLoading: boolean;
  savingProfile: boolean;
  profileIsDirty: boolean;
  onAddManualSkill: (value: string) => boolean;
  onRemoveSkill: (index: number) => void;
  onExposureChange: (field: keyof ExposureValues, value: string) => void;
  onSaveProfile: () => void;
}) {
  const excludedSkillNames = useMemo(
    () => new Set(skills.map((skill) => getSkillKey(skill.name))),
    [skills],
  );

  return (
    <Card className="mt-5 min-w-0 gap-5 rounded-none border-0 border-t border-border bg-card pt-5 pb-0 shadow-none">
      <CardHeader className="px-0">
        <p className="eyebrow">Free profile signals</p>
        <h3 className="font-serif text-2xl font-bold leading-tight">Skills &amp; exposure</h3>
        <CardDescription className="leading-6">
          Resume skills are suggestions. Edit them so your saved profile reflects you.
        </CardDescription>
      </CardHeader>
      <CardContent className="grid gap-6 px-0">
        <div className="grid gap-3">
          <div className="flex items-center justify-between gap-3">
            <span className="eyebrow">Skills</span>
            <span className="text-xs text-muted-foreground">{skills.length}/100</span>
          </div>

          {skills.length > 0 ? (
            <ul className="flex flex-wrap gap-2" aria-label="Skills to save to your profile">
              {skills.map((skill, index) => (
                <li key={getSkillKey(skill.name)} className="max-w-full">
                  <Badge
                    variant={skill.source === "manual" ? "outline" : "secondary"}
                    className="max-w-full gap-1.5 whitespace-normal break-words normal-case tracking-normal"
                  >
                    <span className="min-w-0 break-words [overflow-wrap:anywhere]">{skill.name}</span>
                    <span className="text-[0.625rem] text-muted-foreground">
                      {skill.source === "manual" ? "Manual" : "Suggested"}
                    </span>
                    <button
                      type="button"
                      onClick={() => onRemoveSkill(index)}
                      className="inline-flex min-h-11 min-w-11 shrink-0 items-center justify-center rounded-sm text-muted-foreground transition-colors hover:bg-background/70 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                      aria-label={"Remove " + skill.name}
                    >
                      <X className="size-3" aria-hidden="true" />
                    </button>
                  </Badge>
                </li>
              ))}
            </ul>
          ) : (
            <p className="text-sm leading-6 text-muted-foreground">
              No skills suggested yet. Add the ones that best represent your experience.
            </p>
          )}

          <div className="grid gap-2">
            <Label className="eyebrow" htmlFor="manual-skill">
              Add a skill
            </Label>
            <SkillCatalogPicker
              id="manual-skill"
              streamKey={streamKey}
              exclude={excludedSkillNames}
              describedById="manual-skill-help"
              onAddSkill={onAddManualSkill}
            />
          </div>
          <p id="manual-skill-help" className="text-xs leading-5 text-muted-foreground">
            Add or remove suggestions before saving. You can save up to 100 skills.
          </p>
        </div>

        <div className="grid gap-4 border-t border-border pt-5">
          <div className="grid gap-2.5">
            <Label className="eyebrow" htmlFor="profile-experience">
              Experience
            </Label>
            <Input
              id="profile-experience"
              value={exposure.experience}
              onChange={(event) => onExposureChange("experience", event.target.value)}
              placeholder="e.g. Two internships, campus leadership, freelance projects"
              maxLength={500}
            />
          </div>
          <div className="grid gap-2.5">
            <Label className="eyebrow" htmlFor="profile-notes">
              Notes
            </Label>
            <Textarea
              id="profile-notes"
              rows={4}
              value={exposure.notes}
              onChange={(event) => onExposureChange("notes", event.target.value)}
              placeholder="Anything else you want to remember about your goals or exposure"
              maxLength={2000}
              className="resize-y bg-background/60 leading-6 shadow-soft"
            />
          </div>
        </div>
      </CardContent>
      <CardFooter className="flex-col items-stretch gap-3 px-0">
        <p className="text-xs leading-5 text-muted-foreground" role={accountLoading ? "status" : undefined}>
          {accountLoading
            ? "Loading saved profile details…"
            : "Save the suggestions and notes you want to keep in your profile."}
        </p>
        <Button
          type="button"
          onClick={onSaveProfile}
          disabled={savingProfile || !profileIsDirty || accountLoading}
          className="min-h-11 w-full"
        >
          {savingProfile ? (
            <Loader2 className="animate-spin" aria-hidden="true" />
          ) : (
            <Sparkles aria-hidden="true" />
          )}
          {savingProfile ? "Saving…" : "Save to profile"}
        </Button>
      </CardFooter>
    </Card>
  );
}

function SkillCatalogPicker({
  id,
  streamKey,
  exclude,
  describedById,
  onAddSkill,
}: {
  id: string;
  streamKey: string | null;
  exclude: ReadonlySet<string>;
  describedById?: string;
  onAddSkill: (value: string) => boolean;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const searchInputRef = useRef<HTMLInputElement>(null);
  const searchInputId = useId();
  const skillListId = useId();
  const resultCountId = useId();
  const trimmedQuery = query.trim();
  const matchingSkills = useMemo(
    () => catalogSkills({ streamKey, query, exclude, limit: 60 }),
    [exclude, query, streamKey],
  );

  function handleOpenChange(nextOpen: boolean) {
    setOpen(nextOpen);
    if (!nextOpen) setQuery("");
  }

  function handleSelect(skillName: string) {
    if (onAddSkill(skillName)) {
      handleOpenChange(false);
    }
  }

  function handleOther() {
    if (!trimmedQuery) {
      searchInputRef.current?.focus();
      return;
    }

    if (onAddSkill(trimmedQuery)) {
      handleOpenChange(false);
    }
  }

  return (
    <Popover open={open} onOpenChange={handleOpenChange}>
      <PopoverTrigger asChild>
        <Button
          id={id}
          type="button"
          variant="outline"
          className="min-h-11 w-full justify-between font-normal"
          aria-expanded={open}
          aria-describedby={describedById}
        >
          <span className="min-w-0 flex-1 truncate text-left">Add a skill</span>
          <ChevronDown className="shrink-0 text-muted-foreground" aria-hidden="true" />
        </Button>
      </PopoverTrigger>
      <PopoverContent
        align="start"
        aria-label="Add a skill"
        className="w-[min(22rem,calc(100vw-2rem))] p-2"
        onOpenAutoFocus={(event) => {
          event.preventDefault();
          searchInputRef.current?.focus();
        }}
      >
        <div className="relative">
          <Search
            aria-hidden="true"
            className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted-foreground"
          />
          <label htmlFor={searchInputId} className="sr-only">
            Search skills
          </label>
          <Input
            ref={searchInputRef}
            id={searchInputId}
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Search skills..."
            maxLength={80}
            autoComplete="off"
            aria-controls={skillListId}
            aria-describedby={resultCountId}
            className="pl-9"
          />
        </div>

        <p id={resultCountId} className="sr-only" aria-live="polite">
          {matchingSkills.length +
            " " +
            (matchingSkills.length === 1 ? "skill" : "skills") +
            " available"}
        </p>

        <ul
          id={skillListId}
          aria-label="Skills"
          className="mt-2 max-h-72 space-y-0.5 overflow-y-auto pr-1"
        >
          {matchingSkills.length === 0 ? (
            <li className="px-2 py-6 text-center text-sm text-muted-foreground">
              {trimmedQuery
                ? "No skills match \"" + trimmedQuery + "\"."
                : "No skills available."}
            </li>
          ) : (
            matchingSkills.map((skill) => (
              <li key={skill.name}>
                <button
                  type="button"
                  aria-pressed={false}
                  onClick={() => handleSelect(skill.name)}
                  className={cn(
                    "flex min-h-11 w-full items-center gap-3 rounded-sm px-2 py-2 text-left text-sm transition-colors duration-200 ease-[var(--ease-premium)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                    "hover:bg-accent/70 hover:text-accent-foreground",
                  )}
                >
                  <span className="min-w-0 flex-1 truncate">{skill.name}</span>
                </button>
              </li>
            ))
          )}
        </ul>

        <div className="mt-2 border-t border-border pt-2">
          <button
            type="button"
            aria-pressed={false}
            onClick={handleOther}
            className={cn(
              "flex min-h-11 w-full items-center rounded-sm px-2 py-2 text-left text-sm transition-colors duration-200 ease-[var(--ease-premium)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
              "hover:bg-accent/70 hover:text-accent-foreground",
            )}
          >
            <span className="min-w-0 flex-1 truncate">
              {trimmedQuery
                ? "Other — add \"" + trimmedQuery + "\""
                : "Other — type a custom skill"}
            </span>
          </button>
        </div>
      </PopoverContent>
    </Popover>
  );
}
