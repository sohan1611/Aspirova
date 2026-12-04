import type { Metadata } from "next";
import ReferralPage from "@/components/ReferralPage";

export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "Invite",
  description:
    "Share Aspirova with friends and earn 30 days of company alerts and the weekly report for each friend who joins.",
};

export default function ReferralRoute() {
  return <ReferralPage />;
}
