"use client";

import { FileSearch } from "lucide-react";
import HeaderAuth from "@/components/HeaderAuth";
import { Card, CardDescription, CardFooter, CardHeader } from "@/components/ui/card";

export function SignedOutCard() {
  return (
    <Card className="mx-auto max-w-2xl border-primary/20 text-center shadow-none">
      <CardHeader className="justify-items-center px-5 sm:px-8">
        <div className="mb-1 rounded-xl border border-primary/20 bg-primary/10 p-3">
          <FileSearch className="size-6 text-primary" aria-hidden="true" />
        </div>
        <p className="eyebrow">Resume workspace</p>
        <h2 className="font-serif text-2xl font-bold leading-tight sm:text-3xl">
          Sign in to check your resume
        </h2>
        <CardDescription className="max-w-lg leading-6">
          Use your Aspirova account to save your resume, review skills and check an ATS readiness estimate.
        </CardDescription>
      </CardHeader>
      <CardFooter className="justify-center px-5 sm:px-8">
        <HeaderAuth triggerLabel="Sign in to continue" triggerSize="default" />
      </CardFooter>
    </Card>
  );
}
