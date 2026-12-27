import Link from "next/link";
import { browsePages, type BrowseCategory } from "@/lib/browse";

export default function BrowseLinks({ category }: { category: BrowseCategory }) {
  return (
    <nav className="mt-12 space-y-6 border-t border-border pt-6" aria-label="Browse by city and role">
      <Link href="/collections" className="text-sm underline underline-offset-4">Browse collections</Link>
      {(["place", "role"] as const).map((kind) => (
        <div key={kind}>
          <h2 className="eyebrow">{kind === "place" ? "Browse by city" : "Browse by role"}</h2>
          <ul className="mt-3 flex flex-wrap gap-x-5 gap-y-3 text-sm">
            {browsePages(category, kind).map((page) => (
              <li key={page.path}>
                <Link className="underline underline-offset-4" href={page.path}>
                  {page.label}
                </Link>
              </li>
            ))}
          </ul>
        </div>
      ))}
    </nav>
  );
}
