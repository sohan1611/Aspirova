"use client";

import { Check } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardFooter, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Skeleton } from "@/components/ui/skeleton";
import { getAccount, getEmailSample, type EmailSample, type EmailSampleKind } from "@/lib/api";
import { useCurrency } from "@/lib/country";
import { withNewTabLinks } from "@/lib/emailPreview";
import { FEATURE_LABELS } from "@/lib/planFeatures";
import type { PlanPublic, PlanState } from "@/lib/types";
import { useSession } from "@/lib/useSession";
import { cn } from "@/lib/utils";
import SubscribeButton from "./SubscribeButton";
import WaitlistForm from "./WaitlistForm";

function featureLines(features: PlanPublic["features"]): { key: string; line: string }[] {
  return FEATURE_LABELS.flatMap(([key, label]) => {
    const line = label(features[key]);
    return line === null ? [] : [{ key, line }];
  });
}

function EmailSampleExample({ kind }: { kind: EmailSampleKind }) {
  const [open, setOpen] = useState(false);
  const [sample, setSample] = useState<EmailSample | null>(null);
  const [state, setState] = useState<"loading" | "ready" | "error">("loading");
  const requestRef = useRef(0);
  const title = kind === "company-alert"
    ? "Example: company alert email"
    : "Example: weekly career report";

  async function loadSample() {
    const requestId = ++requestRef.current;
    setState("loading");
    setSample(null);
    try {
      const result = await getEmailSample(kind);
      if (requestRef.current !== requestId) return;
      setSample(result);
      setState("ready");
    } catch {
      if (requestRef.current !== requestId) return;
      setState("error");
    }
  }

  return (
    <Dialog open={open} onOpenChange={(nextOpen) => {
      setOpen(nextOpen);
      if (nextOpen) void loadSample();
      else requestRef.current += 1;
    }}>
      <DialogTrigger asChild>
        <button
          type="button"
          className="inline-flex min-h-6 items-center text-xs font-medium text-primary underline-offset-4 outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background"
        >
          See an example
        </button>
      </DialogTrigger>
      <DialogContent className="max-h-[calc(100dvh-2rem)] grid-rows-[auto_minmax(0,1fr)] sm:max-w-2xl">
        {/* Clear the 44px close button that sits top-right on phones. */}
        <DialogHeader className="pr-10 sm:pr-6">
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription>
            Sample email with example data. These are not real listings.
          </DialogDescription>
        </DialogHeader>
        {state === "loading" ? (
          <div role="status" className="space-y-2">
            <p className="text-sm text-muted-foreground">Loading example…</p>
            <Skeleton className="h-[60dvh] w-full" />
          </div>
        ) : state === "error" ? (
          <div className="space-y-3">
            <p role="alert" className="text-sm text-muted-foreground">
              We couldn&apos;t load the example. Please try again.
            </p>
            <Button type="button" variant="outline" size="sm" onClick={() => void loadSample()}>
              Retry
            </Button>
          </div>
        ) : sample ? (
          <div className="min-h-0 space-y-2 overflow-y-auto">
            <p className="text-sm text-muted-foreground">Subject: {sample.subject}</p>
            <iframe
              title={title}
              sandbox="allow-popups allow-popups-to-escape-sandbox"
              srcDoc={withNewTabLinks(sample.html)}
              className="h-[60dvh] w-full rounded-md border border-border bg-white"
            />
          </div>
        ) : null}
      </DialogContent>
    </Dialog>
  );
}

function rupees(paise: number): string {
  return `₹${Math.round(paise / 100)}`;
}

function formatDate(date: string): string {
  return new Intl.DateTimeFormat("en-GB", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    timeZone: "UTC",
  }).format(new Date(date));
}

interface Tier {
  name: string;
  highlight?: boolean;
  free?: PlanPublic;
  monthly?: PlanPublic;
  annual?: PlanPublic;
}

// The badge straddles the card's top edge, and the heritage variant's fill is
// only 10% opaque - so the card's border painted straight through the text. The
// pseudo-element lays an opaque card-coloured layer under the tint (rather than
// replacing it) so the intended tint survives and the border stops showing.
const EDGE_BADGE_CLASS_NAME =
  "absolute -top-3 left-1/2 z-10 -translate-x-1/2 before:absolute before:inset-0 before:-z-10 before:bg-card";
const BILLING_PERIODS = ["monthly", "annual"] as const;
const DISABLED_STATUS_BUTTON_CLASS_NAME =
  "h-auto min-h-9 w-full whitespace-normal py-2 text-center leading-snug";

function BillingTogglePlaceholder() {
  return (
    <div
      role="group"
      aria-label="Billing period"
      aria-busy="true"
      aria-disabled="true"
      className="inline-flex rounded-md border border-border bg-muted p-1"
    >
      {BILLING_PERIODS.map((period) => (
        <div
          key={period}
          className="relative rounded-sm px-4 py-1.5 text-sm font-medium capitalize"
          aria-hidden="true"
        >
          <span className="invisible">
            {period}
            {period === "annual" && (
              <span className="ml-1.5 text-xs">Save ~15%</span>
            )}
          </span>
          <Skeleton
            className={cn(
              "absolute left-4 top-1/2 h-4 -translate-y-1/2",
              period === "annual" ? "right-4" : "w-14",
            )}
          />
        </div>
      ))}
    </div>
  );
}

function BillingPricePlaceholder() {
  return (
    <>
      <Skeleton className="h-10 w-24" />
      <Skeleton className="h-4 w-7" />
    </>
  );
}

export default function PricingPlans({
  plans,
  paymentsEnabled,
  source,
}: {
  plans: PlanPublic[];
  paymentsEnabled: boolean;
  source: "api" | "fallback";
}) {
  const isFallback = source === "fallback";
  const [billingOverride, setBillingOverride] = useState<
    "monthly" | "annual" | null
  >(null);
  const { currency, hydrated } = useCurrency();
  const session = useSession();
  const accessToken = session?.access_token;
  const [planResult, setPlanResult] = useState<{
    accessToken: string;
    currentPlan: PlanState | null;
  } | null>(null);
  const planRequestRef = useRef(0);

  const currentPlan =
    planResult && planResult.accessToken === accessToken ? planResult.currentPlan : null;
  // Default the toggle to the subscriber's own billing period (annual for
  // signed-out/free); once they click the toggle their override wins.
  const billing: "monthly" | "annual" =
    billingOverride ??
    (currentPlan?.billing === "monthly" || currentPlan?.billing === "annual"
      ? currentPlan.billing
      : "annual");
  const currentPlanKey = currentPlan?.key ?? null;
  const isLiteSubscriber = currentPlanKey === "pro_lite_monthly" || currentPlanKey === "pro_lite_annual";
  const planLoading = Boolean(accessToken) && planResult?.accessToken !== accessToken;
  const billingLoading = planLoading && billingOverride === null;
  const hasActiveSubscription = currentPlan !== null;

  const refreshPlan = useCallback(async () => {
    const requestId = planRequestRef.current + 1;
    planRequestRef.current = requestId;

    if (!accessToken) return;

    try {
      const account = await getAccount(accessToken);
      if (planRequestRef.current !== requestId) return;
      setPlanResult({
        accessToken,
        currentPlan: account.plan.status !== "free" ? account.plan : null,
      });
    } catch {
      if (planRequestRef.current !== requestId) return;
      setPlanResult({ accessToken, currentPlan: null });
    }
  }, [accessToken]);

  useEffect(() => {
    // set-state-in-effect targets SYNCHRONOUS setState cascades. refreshPlan
    // only sets state after an awaited fetch resolves, and guards every write
    // behind planRequestRef so a stale response cannot land.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void refreshPlan();
    return () => {
      planRequestRef.current += 1;
    };
  }, [refreshPlan]);

  const byKey = Object.fromEntries(plans.map((p) => [p.key, p]));
  const tiers: Tier[] = [
    { name: "Free", free: byKey.free },
    { name: "Pro", highlight: true, monthly: byKey.pro_monthly, annual: byKey.pro_annual },
  ];
  return (
    <div>
      <div className="flex justify-center">
        <div className="flex flex-col items-center gap-2">
          {billingLoading ? (
            <BillingTogglePlaceholder />
          ) : (
            <div
              role="group"
              aria-label="Billing period"
              className="inline-flex rounded-md border border-border bg-muted p-1"
            >
              {BILLING_PERIODS.map((period) => (
                <button
                  key={period}
                  type="button"
                  aria-pressed={billing === period}
                  onClick={() => setBillingOverride(period)}
                  className={cn(
                    "rounded-sm px-4 py-1.5 text-sm font-medium capitalize outline-none transition-colors duration-150 focus-visible:ring-2 focus-visible:ring-ring",
                    billing === period
                      ? "bg-background text-foreground shadow-xs"
                      : "text-muted-foreground hover:text-foreground",
                  )}
                >
                  {period}
                  {period === "annual" && (
                    <span className="ml-1.5 text-xs text-primary">Save ~15%</span>
                  )}
                </button>
              ))}
            </div>
          )}
          {hydrated && (
            <p className="text-xs font-medium text-muted-foreground">
              {currency === "INR"
                ? "Prices shown in ₹ (INR) · India"
                : "You're outside India — USD pricing is being finalized."}
            </p>
          )}
        </div>
      </div>

      {isLiteSubscriber && (
        <p className="mt-5 text-center text-sm text-muted-foreground">
          You&apos;re on Pro Lite — it stays at your current price until you cancel or upgrade.
        </p>
      )}

      <div className="mt-8 grid gap-6 md:grid-cols-2">
        {tiers.map((tier) => {
          const plan =
            tier.free ??
            (billingLoading
              ? (tier.monthly ?? tier.annual)
              : billing === "annual"
                ? (tier.annual ?? tier.monthly)
                : tier.monthly);
          if (!plan) return null;

          const isFree = tier.name === "Free";
          const price = isFree ? "Free" : rupees(plan.price_paise);
          const billingSuffix = isFree ? null : plan.billing === "annual" ? "/yr" : "/mo";
          const usdPricingPending = !isFree && currency === "USD";
          const isCurrentPlan = currentPlanKey != null && plan.key === currentPlanKey;
          const isCurrentTier =
            currentPlanKey != null &&
            (tier.monthly?.key === currentPlanKey || tier.annual?.key === currentPlanKey);
          const availableAfter =
            currentPlan?.cancel_at_period_end && currentPlan.current_period_end
              ? `Available after ${formatDate(currentPlan.current_period_end)}`
              : null;

          return (
            <Card
              key={tier.name}
              className={cn(
                "relative py-8 shadow-soft transition-[transform,box-shadow,border-color] duration-300 ease-premium",
                !isFree && "hover:-translate-y-0.5 hover:[box-shadow:var(--shadow-md)]",
                tier.highlight && "border-primary/40 shadow-soft-md",
              )}
            >
              {isCurrentPlan ? (
                <Badge variant="heritage" className={EDGE_BADGE_CLASS_NAME}>
                  Current plan
                </Badge>
              ) : tier.highlight ? (
                <Badge variant="heritage" className={EDGE_BADGE_CLASS_NAME}>
                  Recommended
                </Badge>
              ) : null}
              <CardHeader>
                <CardTitle className="eyebrow">{tier.name}</CardTitle>
                <div className="flex items-baseline gap-1.5">
                  {billingLoading && !isFree ? (
                    <BillingPricePlaceholder />
                  ) : usdPricingPending ? (
                    <p className="text-sm font-medium text-muted-foreground">
                      USD pricing coming soon
                    </p>
                  ) : (
                    <>
                      <p className="tnum font-serif text-4xl font-semibold tracking-tight text-foreground">
                        {price}
                      </p>
                      {billingSuffix && (
                        <span className="text-sm font-normal text-muted-foreground">
                          {billingSuffix}
                        </span>
                      )}
                    </>
                  )}
                </div>
              </CardHeader>
              <CardContent className="flex-1">
                <ul className="space-y-3 text-sm leading-6 text-muted-foreground">
                  <li className="flex items-start gap-2.5">
                    <Check className="mt-1 size-4 shrink-0 text-primary" aria-hidden="true" />
                    <span>Unlimited saved listings and application tracking</span>
                  </li>
                  {featureLines(plan.features).map(({ key, line }) => (
                    <li key={key} className="flex items-start gap-2.5">
                      <Check
                        className="mt-1 size-4 shrink-0 text-primary"
                        aria-hidden="true"
                      />
                      <span>
                        {line}{" "}
                        {key === "instant_alerts" && <EmailSampleExample kind="company-alert" />}
                        {key === "weekly_report" && <EmailSampleExample kind="weekly-report" />}
                      </span>
                    </li>
                  ))}
                </ul>
              </CardContent>
              <CardFooter>
                {isFree ? (
                  <Button variant="outline" className="w-full" disabled>
                    Included today
                  </Button>
                ) : isFallback ? (
                  <Button
                    variant={tier.highlight ? "default" : "outline"}
                    className={DISABLED_STATUS_BUTTON_CLASS_NAME}
                    disabled
                  >
                    Checkout is temporarily unavailable. Prices shown may be out of date.
                  </Button>
                ) : planLoading ? (
                  <Button
                    variant={tier.highlight ? "default" : "outline"}
                    className="w-full"
                    disabled
                  >
                    Loading…
                  </Button>
                ) : isCurrentPlan ? (
                  <Button
                    variant={tier.highlight ? "default" : "outline"}
                    className={DISABLED_STATUS_BUTTON_CLASS_NAME}
                    disabled
                  >
                    Current plan
                  </Button>
                ) : isLiteSubscriber && !availableAfter && paymentsEnabled && currency === "INR" ? (
                  <Button asChild className="w-full">
                    <Link href="/account?section=subscription">Upgrade to Pro</Link>
                  </Button>
                ) : hasActiveSubscription ? (
                  <Button
                    variant={tier.highlight ? "default" : "outline"}
                    className={DISABLED_STATUS_BUTTON_CLASS_NAME}
                    disabled
                  >
                    {availableAfter
                      ? availableAfter
                      : isCurrentTier && !isCurrentPlan
                        ? `Current plan · billed ${currentPlan.billing}`
                        : "Cancel your current plan to switch"}
                  </Button>
                ) : paymentsEnabled && currency === "INR" ? (
                  <SubscribeButton
                    planKey={plan.key}
                    planLabel={tier.name}
                    highlight={tier.highlight}
                    onSubscribed={refreshPlan}
                  />
                ) : (
                  <WaitlistForm planLabel={tier.name} highlight={tier.highlight} />
                )}
              </CardFooter>
            </Card>
          );
        })}
      </div>

      {hasActiveSubscription && !isFallback && (
        <p className="mt-5 text-center text-xs text-muted-foreground">
          To change plans, schedule cancellation from your account. You&apos;ll keep access until
          your current subscription ends, then you can return here to subscribe to Pro.
        </p>
      )}

      <p
        className={cn(
          "text-center text-xs text-muted-foreground",
          hasActiveSubscription && !isFallback ? "mt-3" : "mt-5",
        )}
      >
        Cancel anytime · no refunds — see our{" "}
        <Link className="underline underline-offset-4 hover:text-foreground" href="/refunds">
          Refund Policy
        </Link>
      </p>
    </div>
  );
}
