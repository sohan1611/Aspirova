"use client";

import { CalendarRange } from "lucide-react";
import Link from "next/link";
import CareerCalendar from "@/components/career/CareerCalendar";
import HeaderAuth from "@/components/HeaderAuth";
import { Card, CardDescription, CardFooter, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { useSessionState } from "@/lib/useSession";

export default function MyCalendarPage() {
  const { session, resolved } = useSessionState();
  return (
    <main className="mx-auto w-full min-w-0 max-w-6xl px-4 py-10 sm:px-6 sm:py-14">
      <header className="max-w-3xl">
        <p className="eyebrow">Your plan</p>
        <h1 className="mt-3 font-serif text-4xl font-bold leading-tight tracking-tight sm:text-5xl">My career calendar</h1>
        <p className="mt-4 max-w-2xl text-sm leading-6 text-muted-foreground sm:text-base sm:leading-7">
          Dates for the programmes you watch and the listings you save, with your own preparation tasks.{" "}
          <Link href="/calendar" className="text-primary underline underline-offset-4">Find programmes to watch</Link>
        </p>
      </header>
      {session ? (
        // A new account must start from an empty screen, never the last reader's dates.
        <CareerCalendar key={session.user.id} token={session.access_token} />
      ) : !resolved ? (
        <div className="mt-8" role="status"><span className="sr-only">Loading your calendar…</span><Skeleton className="h-40 w-full rounded-xl" /></div>
      ) : (
        <Card className="mx-auto mt-10 max-w-xl text-center shadow-soft">
          <CardHeader>
            <CalendarRange className="mx-auto size-9 text-primary" aria-hidden="true" />
            <CardTitle className="font-serif text-2xl">Sign in to see your calendar</CardTitle>
            <CardDescription>Your watched programmes, saved deadlines and tasks in one place.</CardDescription>
          </CardHeader>
          <CardFooter className="justify-center"><HeaderAuth triggerLabel="Sign in" /></CardFooter>
        </Card>
      )}
    </main>
  );
}
