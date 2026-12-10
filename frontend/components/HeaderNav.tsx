"use client";

import { ChevronDown } from "lucide-react";
import { usePathname } from "next/navigation";
import HoverPrefetchLink from "@/components/HoverPrefetchLink";
import { useState, type ComponentType } from "react";
import type { OpportunitiesMenuProps } from "./OpportunitiesMenu";
import { cn } from "@/lib/utils";

const OPPORTUNITY_LINKS = [
  { href: "/", label: "All opportunities" },
  { href: "/jobs", label: "Jobs" },
  { href: "/internships", label: "Internships" },
  { href: "/remote", label: "Remote" },
  { href: "/scholarships", label: "Scholarships" },
  { href: "/companies", label: "Companies" },
];
const NAV_LINKS = [
  { href: "/competitions", label: "Competitions" },
  { href: "/research", label: "Research" },
  { href: "/programmes", label: "Programmes" },
  { href: "/calendar", label: "Hiring Calendar" },
  { href: "/saved", label: "Saved" },
  { href: "/resume", label: "Matches" },
];
const NAV_CLASS = "relative inline-flex h-16 shrink-0 items-center gap-1 whitespace-nowrap font-serif text-[14px] xl:text-[15px] font-semibold text-foreground/75 transition-colors hover:text-foreground after:absolute after:inset-x-0 after:bottom-0 after:h-0.5 after:bg-transparent";
const ACTIVE_CLASS = "text-primary after:bg-primary";

export default function HeaderNav() {
  const pathname = usePathname();
  const [loadedMenu, setLoadedMenu] = useState<{
    component: ComponentType<OpportunitiesMenuProps>;
    focusFirstItem: boolean;
  } | null>(null);
  const Menu = loadedMenu?.component;
  const opportunitiesActive =
    pathname === "/" || pathname.startsWith("/opportunity/") ||
    OPPORTUNITY_LINKS.some(({ href }) => href !== "/" && (pathname === href || pathname.startsWith(`${href}/`)));
  const triggerClass = cn(NAV_CLASS, opportunitiesActive && ACTIVE_CLASS);

  function openOpportunities(focusFirstItem: boolean) {
    void import("./OpportunitiesMenu").then(({ default: OpportunitiesMenu }) => {
      setLoadedMenu({ component: OpportunitiesMenu, focusFirstItem });
    }).catch(() => {
      // The trigger remains available so the menu can be opened again.
    });
  }

  return (
    <nav aria-label="Main navigation" className="hidden min-w-0 items-center gap-5 xl:flex">
      {Menu ? (
        <Menu links={OPPORTUNITY_LINKS} pathname={pathname} className={triggerClass} active={opportunitiesActive} focusFirstItem={loadedMenu.focusFirstItem} />
      ) : (
        <button
          type="button"
          className={triggerClass}
          aria-current={opportunitiesActive ? "page" : undefined}
          aria-haspopup="menu"
          aria-expanded={false}
          onClick={(event) => openOpportunities(event.detail === 0)}
          onKeyDown={(event) => {
            if (event.key === "ArrowDown") {
              event.preventDefault();
              openOpportunities(true);
            }
          }}
        >
          Opportunities <ChevronDown className="size-3" aria-hidden="true" />
        </button>
      )}
      {NAV_LINKS.map(({ href, label }) => {
        const active = pathname === href || pathname.startsWith(`${href}/`) ||
          (href === "/programmes" && pathname.startsWith("/programme/"));
        return (
          <HoverPrefetchLink
            key={href}
            href={href}
            className={cn(NAV_CLASS, active && ACTIVE_CLASS)}
            aria-current={active ? "page" : undefined}
          >
            {label}
          </HoverPrefetchLink>
        );
      })}
    </nav>
  );
}
