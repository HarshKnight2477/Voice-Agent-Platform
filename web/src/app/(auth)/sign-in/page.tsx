import { Suspense } from "react";
import { AuthForm } from "@/features/auth/auth-form";

export const metadata = { title: "Sign in" };

export default function Page() {
  // Suspense: the form reads ?next= from the address.
  return (
    <Suspense>
      <AuthForm mode="sign-in" />
    </Suspense>
  );
}
