"use client";

import dynamic from "next/dynamic";

export default dynamic(() => import("@/components/AuthWidget"), {
  ssr: false,
  loading: () => <p role="status" className="text-sm text-muted-foreground">Loading sign-in…</p>,
});
