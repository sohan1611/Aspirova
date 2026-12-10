"use client";

import { toast } from "@/lib/toast";
import { Button } from "@/components/ui/button";

export function ToastDemoButton() {
  return (
    <Button variant="outline" onClick={() => toast("Bookmark saved")}>
      Trigger toast
    </Button>
  );
}
