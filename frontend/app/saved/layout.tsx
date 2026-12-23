import type { Metadata } from "next";

export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  robots: { index: false, follow: false },
  title: "Saved opportunities",
};

export default function SavedLayout({ children }: { children: React.ReactNode }) {
  return children;
}
