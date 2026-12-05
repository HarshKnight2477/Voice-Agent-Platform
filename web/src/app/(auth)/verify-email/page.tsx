import { Suspense } from "react";
import { VerifyEmail } from "@/features/auth/email-link-pages";

export const metadata = { title: "Confirm email" };

export default function Page() {
  return (
    <Suspense>
      <VerifyEmail />
    </Suspense>
  );
}
