import { Suspense } from "react";
import { AuthForm } from "@/features/auth/auth-form";

export const metadata = { title: "Create account" };

export default function Page() {
  // Suspense: the form reads ?next= from the address.
  return (
    <Suspense>
      <AuthForm mode="sign-up" />
    </Suspense>
  );
}
