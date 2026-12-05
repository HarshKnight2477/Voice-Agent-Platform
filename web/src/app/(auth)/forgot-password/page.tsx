import { Suspense } from "react";
import { ForgotPassword } from "@/features/auth/email-link-pages";

export const metadata = { title: "Reset password" };

export default function Page() {
  return (
    <Suspense>
      <ForgotPassword />
    </Suspense>
  );
}
