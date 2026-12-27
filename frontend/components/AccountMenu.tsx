"use client";

import type { User } from "@supabase/supabase-js";
import { Bookmark, CalendarRange, FileSearch, Gift, LogOut, Settings } from "lucide-react";
import Link from "next/link";
import AccountAvatar from "@/components/account/AccountAvatar";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { signOutWithFeedback } from "@/lib/signOut";
import { createClient } from "@/lib/supabase/client";

function avatarUrlFor(user: User): string | null {
  const avatarUrl: unknown = user.user_metadata?.avatar_url;
  return typeof avatarUrl === "string" ? avatarUrl : null;
}

export default function AccountMenu({ user }: { user: User }) {
  const supabase = createClient();

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button
          type="button"
          aria-label="Account menu"
          className="inline-flex size-11 items-center justify-center rounded-full outline-none sm:size-9 focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background"
        >
          <AccountAvatar
            email={user.email}
            avatarUrl={avatarUrlFor(user)}
            className="size-9"
          />
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-64">
        <DropdownMenuLabel className="font-normal">
          <span className="block text-xs text-muted-foreground">Signed in as</span>
          <span className="block truncate font-medium text-foreground">
            {user.email ?? "Aspirova member"}
          </span>
        </DropdownMenuLabel>
        <DropdownMenuSeparator />
        <DropdownMenuItem asChild>
          <Link href="/saved">
            <Bookmark aria-hidden="true" />
            Saved
          </Link>
        </DropdownMenuItem>
        <DropdownMenuItem asChild>
          <Link href="/my-calendar">
            <CalendarRange aria-hidden="true" />
            My calendar
          </Link>
        </DropdownMenuItem>
        <DropdownMenuItem asChild>
          <Link href="/resume">
            <FileSearch aria-hidden="true" />
            Resume check
          </Link>
        </DropdownMenuItem>
        <DropdownMenuItem asChild>
          <Link href="/referral">
            <Gift aria-hidden="true" />
            Invite
          </Link>
        </DropdownMenuItem>
        <DropdownMenuItem asChild>
          <Link href="/account">
            <Settings aria-hidden="true" />
            Account
          </Link>
        </DropdownMenuItem>
        <DropdownMenuItem onSelect={() => void signOutWithFeedback(supabase)}>
          <LogOut aria-hidden="true" />
          Sign out
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
