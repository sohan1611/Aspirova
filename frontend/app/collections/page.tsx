import type { Metadata } from "next";
import Link from "next/link";
import { COLLECTION_INDEX, collectionPath } from "@/lib/collections";

export const metadata: Metadata = {
  title: "Collections",
  description: "Browse curated groups of internships, jobs, research programmes and hackathons.",
  alternates: { canonical: "/collections" },
};

export default function CollectionsPage() {
  return (
    <main className="mx-auto w-full max-w-5xl px-4 py-10 sm:px-6 sm:py-14">
      <h1 className="font-serif text-4xl font-bold sm:text-5xl">Collections</h1>
      <ul className="mt-8 grid gap-4 sm:grid-cols-2">
        {COLLECTION_INDEX.map(collection => (
          <li key={collection.slug} className="rounded-lg border border-border bg-card p-5">
            <h2 className="font-serif text-xl font-bold">
              <Link className="underline-offset-4 hover:underline" href={collectionPath(collection.slug)}>{collection.title}</Link>
            </h2>
            <p className="mt-2 text-sm text-muted-foreground">{collection.description}</p>
          </li>
        ))}
      </ul>
    </main>
  );
}
