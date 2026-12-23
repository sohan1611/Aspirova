import type { ReactNode } from "react";
import Link from "next/link";
import { DESK_BLOCKS, validDeskBlock, type DeskBlock, type DeskKey, type HomeDesk } from "@/lib/home";

export const linkClass = "inline-flex min-h-11 items-center rounded text-sm font-medium text-primary underline-offset-4 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring";
export const blocks: Record<DeskKey, { title: string; empty: string; href: string; action: string }> = {
  matches: { title: "New matches", empty: "Set interests or add skills to find relevant new roles.", href: "/account?section=profile", action: "Set interests" },
  deadlines: { title: "Next deadlines", empty: "Save listings or watch programmes to track explicit deadlines here.", href: "/calendar", action: "Open the calendar" },
  followed: { title: "Companies you follow", empty: "No recent roles from your follows. Follow a company to watch for updates.", href: "/companies", action: "Follow a company" },
  applications: { title: "Unfinished applications", empty: "Save a listing and move it to Planned to start tracking your next step.", href: "/#feed-search", action: "Find a listing to save" },
  warnings: { title: "Verification warnings", empty: "No closure or safety warnings on your tracked listings. Check saved targets before applying.", href: "/saved", action: "Review saved listings" },
};

export default function HomeDeskFrame({ data, loading, error, renderBlock, signedIn = true }: {
  data?: Partial<HomeDesk> | null;
  loading: boolean;
  signedIn?: boolean;
  error?: boolean;
  renderBlock?: (key: DeskKey, block: DeskBlock<unknown> | null) => ReactNode;
}) {
  const Heading = signedIn ? "h1" : "h2";
  const BlockHeading = signedIn ? "h2" : "h3";
  return <>
    <div className="flex flex-wrap items-center justify-between gap-x-4">
      <div>
        <p className="eyebrow text-primary">Your almanac</p>
        <Heading id="home-desk-title" className="mt-2 font-serif text-3xl font-bold">Your action desk</Heading>
      </div>
      <Link href="#feed-search" className={linkClass}>Browse the full feed ↓</Link>
    </div>
    <p className="mt-2 text-sm text-muted-foreground">New roles discovered in the last 14 days, ranked by your saved interests and skills. Dates and sources need your final check.</p>
    <p role="status" className="sr-only">{loading ? "Loading your action desk" : error ? "Action desk unavailable. The full feed is below." : "Action desk updated"}</p>
    <div className="mt-4 grid gap-4 md:grid-cols-2 xl:grid-cols-3">
      {DESK_BLOCKS.map(blockKey => {
        const block = data?.[blockKey];
        const valid = validDeskBlock(block);
        return <section key={blockKey} aria-labelledby={`desk-${blockKey}`} aria-busy={loading} className="flex h-80 min-w-0 flex-col rounded-lg border border-border bg-card p-4">
          <BlockHeading id={`desk-${blockKey}`} className="font-serif text-xl font-bold">{blocks[blockKey].title}{valid && !loading ? ` (${block.count})` : ""}</BlockHeading>
          <div className="mt-2 min-h-0 flex-1 overflow-y-auto [overflow-wrap:anywhere]">
            {loading ? <div aria-hidden="true" className="animate-pulse space-y-4 pt-2"><div className="h-5 w-4/5 rounded bg-muted" /><div className="h-4 w-1/2 rounded bg-muted" /><div className="h-5 w-3/4 rounded bg-muted" /></div> : renderBlock?.(blockKey, valid ? block : null)}
          </div>
          <Link href={blocks[blockKey].href} className={`${linkClass} mt-2 shrink-0`}>{blocks[blockKey].action}</Link>
        </section>;
      })}
    </div>
  </>;
}
