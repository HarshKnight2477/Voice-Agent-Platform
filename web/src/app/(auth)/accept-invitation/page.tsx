import { Suspense } from "react";
import { AcceptInvitation } from "@/features/auth/email-link-pages";

export const metadata = { title: "Join the team" };

export default function Page() {
  return (
    <Suspense>
      <AcceptInvitation />
    </Suspense>
  );
}
