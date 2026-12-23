import { EMAIL_CAPACITY_NOTICE } from "@/lib/emailCapacity";
import type { Metadata } from "next";
import Script from "next/script";
import PricingPlans from "@/components/PricingPlans";
import { getPlans } from "@/lib/api";
import planCatalogFallback from "@/lib/planCatalogFallback.json";
import type { PlanPublic } from "@/lib/types";

const FALLBACK_PLANS = planCatalogFallback as PlanPublic[];

export const metadata: Metadata = {
  alternates: { canonical: "/pricing" },
  title: "Pricing",
  description:
    "Compare Aspirova Free and Pro. At ₹49/month or ₹499/year, Pro includes company alerts after each daily crawl, a weekly report and more room to follow companies.",
};

export default async function PricingPage() {
  const paymentsEnabled = process.env.NEXT_PUBLIC_PAYMENTS_ENABLED === "true";
  let source: "api" | "fallback" = "api";
  let plans: PlanPublic[];
  try {
    plans = await getPlans();
  } catch {
    plans = FALLBACK_PLANS;
    source = "fallback";
  }

  return (
    <main className="mx-auto max-w-4xl px-4 py-12">
      {paymentsEnabled && source === "api" && (
        <Script src="https://checkout.razorpay.com/v1/checkout.js" strategy="afterInteractive" />
      )}
      <header className="mx-auto max-w-3xl text-center">
        <p className="eyebrow">Membership</p>
        <h1 className="mt-3 font-serif text-4xl font-bold leading-tight tracking-tight text-foreground sm:text-5xl">
          Simple, honest pricing
        </h1>
        <p className="mx-auto mt-4 max-w-2xl text-sm leading-6 text-muted-foreground sm:text-base sm:leading-7">
          Browse the feed for free. Pro includes company alerts after each daily crawl that finds a
          matching role, with no one-email-per-day cap. Pro also includes a weekly report and lets
          you follow more companies.
        </p>
        <p className="mt-3 text-sm text-muted-foreground">{EMAIL_CAPACITY_NOTICE}</p>
      </header>

      <div className="mt-10">
        <PricingPlans plans={plans} paymentsEnabled={paymentsEnabled} source={source} />
        <p className="mt-3 text-center text-xs text-muted-foreground">
          We send alerts after our crawlers detect a listing. Crawlers currently run once a day,
          so timing depends on when the source publishes and when the crawl runs.
        </p>
      </div>
    </main>
  );
}
