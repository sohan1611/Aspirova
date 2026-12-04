"use client";

import type { ReactNode } from "react";
import { useDeadlinePassed } from "@/lib/useDeadlinePassed";

export default function DeadlineSwitch({ deadline, expired, children }: {
  deadline?: string | null;
  expired: ReactNode;
  children: ReactNode;
}) {
  return useDeadlinePassed(deadline) ? expired : children;
}
