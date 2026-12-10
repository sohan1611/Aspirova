"use client";

import { Menu } from "lucide-react";
import dynamic from "next/dynamic";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
  SheetTrigger,
} from "@/components/ui/sheet";

const MobileNavLinks = dynamic(() => import("./MobileNavLinks"), {
  loading: () => <p role="status" className="px-4 pb-4 text-sm text-muted-foreground">Loading navigation...</p>,
});

export default function MobileNav() {
  const [open, setOpen] = useState(false);
  return (
    <Sheet open={open} onOpenChange={setOpen}>
      <SheetTrigger asChild>
        <Button
          type="button"
          variant="ghost"
          size="icon"
          className="xl:hidden"
          aria-label="Open menu"
        >
          <Menu className="size-5" aria-hidden="true" />
        </Button>
      </SheetTrigger>
      <SheetContent side="left">
        <SheetHeader className="border-b border-border">
          <SheetTitle className="font-serif text-xl">Menu</SheetTitle>
          <SheetDescription className="sr-only">
            Navigate to another section of Aspirova.
          </SheetDescription>
        </SheetHeader>
        <MobileNavLinks onNavigate={() => setOpen(false)} />
      </SheetContent>
    </Sheet>
  );
}
