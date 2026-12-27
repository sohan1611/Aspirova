import type { Metadata } from "next";

export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  robots: { index: false, follow: false },
  title: "My career calendar",
};

export default function MyCalendarLayout({ children }: { children: React.ReactNode }) {
  return children;
}
