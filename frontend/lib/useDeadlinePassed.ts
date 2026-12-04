"use client";

import { useCallback, useSyncExternalStore } from "react";
import { isDeadlinePast } from "./deadline";

const MAX_TIMEOUT = 2_147_483_647;

export function useDeadlinePassed(deadline?: string | null, serverPassed = false): boolean {
  const subscribe = useCallback((update: () => void) => {
    const end = deadline ? Date.parse(deadline) : NaN;
    if (!Number.isFinite(end) || serverPassed) return () => {};

    let timer: ReturnType<typeof setTimeout>;
    function watch() {
      clearTimeout(timer);
      const remaining = end - Date.now();
      if (remaining > 0) timer = setTimeout(watch, Math.min(remaining, MAX_TIMEOUT));
      update();
    }
    watch();
    window.addEventListener("focus", watch);
    return () => {
      clearTimeout(timer);
      window.removeEventListener("focus", watch);
    };
  }, [deadline, serverPassed]);
  return useSyncExternalStore(
    subscribe,
    () => serverPassed || (!!deadline && isDeadlinePast(deadline)),
    () => serverPassed,
  );
}
