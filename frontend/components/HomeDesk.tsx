"use client";

import dynamic from "next/dynamic";
import HomeDeskFrame from "@/components/HomeDeskFrame";
import { useSessionState } from "@/lib/useSession";

const SignedInHomeDesk = dynamic(() => import("./SignedInHomeDesk"), {
  loading: () => <HomeDeskFrame loading signedIn />,
});

export default function HomeActionDesk() {
  const { session, resolved } = useSessionState();

  if (resolved && !session) return null;
  return (
    <section aria-labelledby="home-desk-title" className={"border-b border-border py-5 sm:py-8" + (!session ? " auth-show-while-pending" : "")}>
      {session ? <SignedInHomeDesk token={session.access_token} /> : <HomeDeskFrame loading signedIn={false} />}
    </section>
  );
}
