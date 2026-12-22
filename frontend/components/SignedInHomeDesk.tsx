"use client";

import { Component, useEffect, useState, type ReactNode } from "react";
import Link from "next/link";
import DeadlineTime from "@/components/calendar/DeadlineTime";
import { deadlineDate } from "@/lib/calendar";
import { formatDateUtc } from "@/lib/date";
import ActionSource from "@/components/ActionSource";
import HomeDeskFrame, { blocks, linkClass } from "@/components/HomeDeskFrame";
import FreshnessLabel from "@/components/FreshnessLabel";
import ListingFreshness from "@/components/ListingFreshness";
import { actionDateLabel, stageLabel } from "@/lib/actionCenter";
import { getHomeDesk } from "@/lib/api";
import type { DeskBlock, DeskDeadline, DeskKey, HomeDesk } from "@/lib/home";
import type { OpportunityListItem, SavedOpportunityItem } from "@/lib/types";

function FailedBlock({ blockKey, retry }: { blockKey: DeskKey; retry: () => void }) {
  return <div className="text-sm text-muted-foreground">
    <p>Couldn&apos;t load {blocks[blockKey].title.toLowerCase()}.</p>
    <button type="button" onClick={retry} className={linkClass}>Try again</button>
    <p><Link href={blocks[blockKey].href} className={linkClass}>{blocks[blockKey].action}</Link></p>
  </div>;
}

class BlockBoundary extends Component<{ children: ReactNode; fallback: ReactNode }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }
  render() { return this.state.failed ? this.props.fallback : this.props.children; }
}

function RoleRow({ item }: { item: OpportunityListItem }) {
  return <>
    <Link href={`/opportunity/${item.slug}`} className={`${linkClass} break-words`}>{item.title}</Link>
    <p className="text-xs text-muted-foreground">{item.company?.name}</p>
    <ListingFreshness postedAt={item.posted_at} postedAtKind={item.posted_at_kind} firstSeenAt={item.first_seen_at} />
    <FreshnessLabel item={item} />
  </>;
}

function BlockItems({ blockKey, block }: { blockKey: DeskKey; block: DeskBlock<unknown> }) {
  if (block.items.length === 0) return <p className="text-sm leading-6 text-muted-foreground">
    {blockKey === "matches" && block.reason === "no_new_matches"
      ? "No new matches in the last 14 days. Adjust your interests or explore the full feed below."
      : blocks[blockKey].empty}
  </p>;
  return <ol className="divide-y divide-border">
    {block.items.map((value, index) => {
      if (blockKey === "deadlines") {
        const item = value as DeskDeadline;
        return <li key={`${item.kind}-${item.slug}-${index}`} className="py-2 first:pt-0">
          <Link href={item.kind === "listing" ? `/opportunity/${item.slug}` : `/calendar?q=${encodeURIComponent(item.title)}`} className={linkClass}>{item.title}</Link>
          <p className="text-xs text-muted-foreground">{item.kind === "programme" && item.closes_precision
            ? <>Closes {formatDateUtc(deadlineDate(item.deadline, item.closes_timezone ?? undefined))}{item.closes_precision === "minute" && <> at <DeadlineTime deadline={item.deadline} timezone={item.closes_timezone} /></>}</>
            : <>Explicit deadline · <time dateTime={item.deadline}>{formatDateUtc(item.deadline)}</time></>}</p>
        </li>;
      }
      const item = value as OpportunityListItem;
      const saved = value as SavedOpportunityItem;
      return <li key={item.slug} className="py-2 first:pt-0">
        <RoleRow item={item} />
        {blockKey === "applications" && <p className="mt-1 text-xs text-muted-foreground">{stageLabel(saved.bookmark_status)}{actionDateLabel(saved) ? ` · ${actionDateLabel(saved)}` : " · Add a date or note in Saved"}</p>}
        {(blockKey === "applications" || blockKey === "warnings") && <div className="mt-2"><ActionSource item={saved} /></div>}
      </li>;
    })}
  </ol>;
}

export function HomeDeskView({ data, loading, error, retry }: {
  data: Partial<HomeDesk> | null; loading: boolean; error: boolean; retry: () => void;
}) {
  function renderBlock(blockKey: DeskKey, block: DeskBlock<unknown> | null) {
    const failure = <FailedBlock blockKey={blockKey} retry={retry} />;
    if (error || !block) return failure;
    return <BlockBoundary key={JSON.stringify(block)} fallback={failure}>
      <BlockItems blockKey={blockKey} block={block} />
    </BlockBoundary>;
  }

  return <HomeDeskFrame data={data} loading={loading} error={error} renderBlock={renderBlock} />;
}

export default function SignedInHomeDesk({ token }: { token: string }) {
  const [attempt, setAttempt] = useState(0);
  const [state, setState] = useState<{ token?: string; attempt: number; data: HomeDesk | null; error: boolean }>({ attempt: -1, data: null, error: false });
  useEffect(() => {
    const controller = new AbortController();
    getHomeDesk(token, controller.signal).then(data => {
      if (!controller.signal.aborted) setState({ token, attempt, data, error: false });
    }).catch(() => {
      if (!controller.signal.aborted) setState({ token, attempt, data: null, error: true });
    });
    return () => controller.abort();
  }, [token, attempt]);

  const current = state.token === token && state.attempt === attempt;
  return <HomeDeskView data={current ? state.data : null} loading={!current} error={current && state.error} retry={() => setAttempt(value => value + 1)} />;
}
