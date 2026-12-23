import type { Metadata } from "next";

export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  robots: { index: false, follow: false },
  title: "Account",
  description: "Manage your Aspirova profile, subscription, and account settings.",
};

export default function AccountLayout({ children }: { children: React.ReactNode }) {
  return children;
}
