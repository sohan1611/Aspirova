"use client";

import { useState } from "react";
import { Button } from "@/components/ui/button";
import { updateAccount } from "@/lib/api";
import { MODE_LABELS } from "@/lib/eligibilityComparison";
import { toast } from "@/lib/toast";
import type { EligibilityMode } from "@/lib/types";

export default function MatchesMode({ mode, accessToken }: { mode: EligibilityMode; accessToken: string }) {
  const [updating, setUpdating] = useState(false);
  async function reset() {
    setUpdating(true);
    try {
      await updateAccount(accessToken, { field_profile: { eligibility_mode: "show" } });
    } catch {
      toast.error("Could not update Matches. Try again.");
    } finally {
      setUpdating(false);
    }
  }
  return (
    <div className="mb-3 flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
      <span>{"Matches: " + MODE_LABELS[mode]}</span>
      {mode !== "show" && <Button type="button" size="sm" variant="outline" disabled={updating} onClick={() => void reset()}>Show everything</Button>}
    </div>
  );
}
