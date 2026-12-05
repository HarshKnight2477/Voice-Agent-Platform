import { Suspense } from "react";
import { ResetPassword } from "@/features/auth/email-link-pages";

export const metadata = { title: "Choose a new password" };

export default function Page() {
  return (
    <Suspense>
      <ResetPassword />
    </Suspense>
  );
}
