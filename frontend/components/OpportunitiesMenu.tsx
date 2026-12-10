"use client";

import { useCallback, useRef } from "react";
import { ChevronDown } from "lucide-react";
import HoverPrefetchLink from "@/components/HoverPrefetchLink";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";

export interface OpportunitiesMenuProps {
  links: readonly { href: string; label: string }[];
  pathname: string;
  className: string;
  active: boolean;
  focusFirstItem: boolean;
}

export default function OpportunitiesMenu({ links, pathname, className, active, focusFirstItem }: OpportunitiesMenuProps) {
  const focusOnEntry = useRef(focusFirstItem);
  const focusLink = useCallback((link: HTMLAnchorElement | null) => {
    if (!link || !focusOnEntry.current) return;
    const frame = window.requestAnimationFrame(() => {
      focusOnEntry.current = false;
      link.focus();
    });
    return () => window.cancelAnimationFrame(frame);
  }, []);

  return (
    <DropdownMenu defaultOpen>
      <DropdownMenuTrigger
        className={className}
        aria-current={active ? "page" : undefined}
      >
        Opportunities <ChevronDown className="size-3" aria-hidden="true" />
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start">
        {links.map(({ href, label }, index) => (
          <DropdownMenuItem key={href} asChild>
            <HoverPrefetchLink ref={index === 0 ? focusLink : undefined} href={href} aria-current={pathname === href ? "page" : undefined}>
              {label}
            </HoverPrefetchLink>
          </DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
