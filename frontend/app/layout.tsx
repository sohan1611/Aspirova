import type { Metadata } from "next";
import { Inter, Source_Serif_4, Geist_Mono } from "next/font/google";
import { Suspense } from "react";
import AppFooter from "@/components/AppFooter";
import AccountDeletionToast from "@/components/AccountDeletionToast";
import AppHeader from "@/components/AppHeader";
import MobileTabBar from "@/components/MobileTabBar";
import { BookmarksProvider } from "@/components/BookmarksProvider";
import { ProgrammeWatchesProvider } from "@/components/calendar/ProgrammeWatches";
import OnboardingDialog from "@/components/OnboardingDialog";
import ReferralCapture from "@/components/ReferralCapture";
import { ThemeProvider } from "@/components/theme-provider";
import { Toaster } from "@/components/ui/sonner";
import { APPLY_GATE_SCRIPT } from "@/lib/applyGate";
import { AUTH_PENDING_SCRIPT } from "@/lib/authPending";
import { HOW_IT_WORKS_DISMISSED_SCRIPT } from "@/lib/howItWorks";
import "./globals.css";

const inter = Inter({
  variable: "--font-inter",
  subsets: ["latin"],
});

const geistMono = Geist_Mono({
  variable: "--font-geist-mono",
  subsets: ["latin"],
});

const sourceSerif = Source_Serif_4({
  variable: "--font-source-serif",
  subsets: ["latin"],
  display: "swap",
});

const SITE_URL = "https://www.aspirova.org";
// The production Cloudflare zone injects its own beacon.
const CF_BEACON_TOKEN = process.env.NEXT_PUBLIC_CF_ZONE_WEB_ANALYTICS === "1"
  ? undefined
  : process.env.NEXT_PUBLIC_CF_BEACON_TOKEN;
const TITLE = "Aspirova - Every opportunity. One place.";
const DESCRIPTION =
  "Internships, jobs, hackathons and research programmes for students, gathered daily from company career pages and public sources. Always links to the original listing.";

export const metadata: Metadata = {
  metadataBase: new URL(SITE_URL),
  title: { default: TITLE, template: "%s - Aspirova" },
  description: DESCRIPTION,
  openGraph: {
    title: TITLE,
    description: DESCRIPTION,
    type: "website",
    url: SITE_URL,
    siteName: "Aspirova",
    locale: "en_US",
  },
  twitter: {
    card: "summary_large_image",
    title: TITLE,
    description: DESCRIPTION,
  },
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html
      lang="en"
      className={`${inter.variable} ${geistMono.variable} ${sourceSerif.variable} h-full antialiased`}
      suppressHydrationWarning
    >
      <head>
        {/* Decide likely auth state before first paint to avoid signed-out flashes. */}
        <script dangerouslySetInnerHTML={{ __html: AUTH_PENDING_SCRIPT }} />
        <script dangerouslySetInnerHTML={{ __html: APPLY_GATE_SCRIPT }} />
        <script dangerouslySetInnerHTML={{ __html: HOW_IT_WORKS_DISMISSED_SCRIPT }} />
      </head>
      <body className="min-h-full flex flex-col pb-[calc(5rem+env(safe-area-inset-bottom))] md:pb-0">
        <ThemeProvider attribute="class" forcedTheme="light" disableTransitionOnChange>
          <a
            href="#main-content"
            className="sr-only focus:not-sr-only focus:absolute focus:left-4 focus:top-4 focus:z-[100] focus:rounded-md focus:bg-primary focus:px-4 focus:py-2 focus:text-sm focus:font-medium focus:text-primary-foreground focus:shadow-soft focus:outline-none focus:ring-2 focus:ring-ring"
          >
            Skip to content
          </a>
          <Suspense fallback={null}>
            <ReferralCapture />
          </Suspense>
          <BookmarksProvider>
            <ProgrammeWatchesProvider>
              <AppHeader />
              <div id="main-content" tabIndex={-1} className="flex-1">
                {children}
              </div>
              <Suspense fallback={null}>
                <OnboardingDialog />
              </Suspense>
            </ProgrammeWatchesProvider>
          </BookmarksProvider>
          <AppFooter />
          <MobileTabBar />
          <Toaster />
          <AccountDeletionToast />
        </ThemeProvider>
        {CF_BEACON_TOKEN && (
          <script
            defer
            src="https://static.cloudflareinsights.com/beacon.min.js"
            data-cf-beacon={JSON.stringify({ token: CF_BEACON_TOKEN })}
          />
        )}
      </body>
    </html>
  );
}
