import type { Metadata } from "next";
import ReportIssueForm from "@/components/ReportIssueForm";

export const metadata: Metadata = {
  title: "Report a problem",
  description: "Report a dead link, incorrect information, or a problem with Aspirova.",
  alternates: { canonical: "/report" },
};

export default function ReportPage() {
  return (
    <main className="mx-auto w-full max-w-3xl px-4 py-10 sm:py-14">
      <header className="max-w-2xl">
        <p className="eyebrow">Feedback</p>
        <h1 className="mt-3 font-serif text-4xl font-bold leading-tight tracking-tight text-foreground sm:text-5xl">
          Report a problem
        </h1>
        <p className="mt-4 text-sm leading-6 text-muted-foreground sm:text-base sm:leading-7">
          Found a dead link, incorrect information, or something that isn&apos;t working? Reports
          go straight to the founder so we can fix them quickly.
        </p>
        <p className="mt-3 text-sm leading-6 text-muted-foreground">
          Reports are never shown with your name, and reporting never affects your account or plan.
          {" "}We review reports within 2 days. You can check progress with your report receipt.
        </p>
        <a href="/report/status" className="mt-3 inline-flex min-h-11 items-center text-sm text-primary underline underline-offset-4">Check report status</a>
        <a href="/trust" className="ml-4 inline-flex min-h-11 items-center text-sm text-primary underline underline-offset-4">Trust Center</a>
      </header>

      <section
        className="mt-10 max-w-2xl rounded-lg border border-border bg-card p-6 shadow-soft sm:p-7"
        aria-label="Report a problem"
      >
        <ReportIssueForm />
      </section>
    </main>
  );
}
