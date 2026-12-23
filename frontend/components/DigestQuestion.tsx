"use client";

import dynamic from "next/dynamic";
import { usePathname } from "next/navigation";
import { isQuietPath, mayAskAboutDigest } from "@/lib/digestQuestion";
import { useSession } from "@/lib/useSession";

const DigestQuestionCard = dynamic(() => import("./DigestQuestionCard"), { ssr: false });

/** Asks signed-in readers once whether they want the opportunity digest. */
export default function DigestQuestion() {
  const session = useSession();
  const pathname = usePathname();
  if (!session || isQuietPath(pathname) || !mayAskAboutDigest(session.user.id)) return null;
  return <DigestQuestionCard key={session.user.id} userId={session.user.id} accessToken={session.access_token} />;
}
