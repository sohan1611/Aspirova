"use client";

import { Lightbulb } from "lucide-react";
import { getDivision, getStream, interestsFor, type FieldProfile } from "@/lib/taxonomy";

export function ProfileSignals({ profile }: { profile: FieldProfile }) {
  const stream = getStream(profile.stream);
  const fields = [
    ...(stream ? [stream.label] : []),
    ...profile.divisions.map((key) => getDivision(profile.stream, key)?.label).filter((label): label is string => Boolean(label)),
    ...interestsFor(profile.stream, profile.divisions).filter((interest) => profile.interests.includes(interest.key)).map((interest) => interest.label),
  ];
  if (fields.length === 0) return null;
  return (
    <section className="rounded-lg border border-border bg-card p-6" aria-labelledby="profile-signals-heading">
      <h2 id="profile-signals-heading" className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wide text-muted-foreground"><Lightbulb className="size-4" aria-hidden="true" />Profile signals</h2>
      <ul className="mt-5 flex flex-wrap gap-3">{fields.map((field, index) => <li key={index} className="inline-flex max-w-full items-center gap-2 rounded-full border border-border bg-card px-4 py-2 text-sm"><span className={`size-2 shrink-0 rounded-full ${index === 0 ? "bg-primary" : "bg-secondary"}`} aria-hidden="true" /><span className="break-words">{field}</span></li>)}</ul>
    </section>
  );
}
