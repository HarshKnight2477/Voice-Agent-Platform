import type { Page } from "@playwright/test";
import { expect, linkFor, PASSWORD, test } from "./account";

// The pages account emails link to: confirm email, invitation, forgot and reset password.

// By text: Next.js also keeps an (empty) role="alert" route announcer on every page.
const alert = (page: Page, text: string) => page.getByRole("alert").filter({ hasText: text });

async function signUp(page: Page, email: string, business?: string) {
  await page.getByLabel("Your name").fill("Email Tester");
  if (business) await page.getByLabel("Business name").fill(business);
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Create account" }).click();
}

test("confirm email, invite a teammate, and reset a forgotten password", async ({ page, browser }) => {
  test.setTimeout(120_000);
  const stamp = Date.now();
  const owner = `e2e-owner-${stamp}@example.com`;
  const teammate = `e2e-mate-${stamp}@example.com`;

  // Sign up, then open the confirmation link from the email.
  await page.goto("/sign-up");
  await signUp(page, owner, "Masala House");
  await page.waitForURL(/\/agents\/new/);
  const link = await linkFor(owner, "verify-email");
  // Opened on a device that isn't signed in, the link asks to sign in first.
  const elsewhere = await (await browser.newContext()).newPage();
  await elsewhere.goto(link);
  await expect(elsewhere.getByRole("heading", { name: "Sign in to confirm" })).toBeVisible();
  await elsewhere.context().close();
  await page.goto(link);
  await expect(page.getByRole("heading", { name: "Email confirmed" })).toBeVisible();
  // The link works once.
  await page.reload();
  await expect(alert(page, "invalid or has expired")).toBeVisible();

  // Invite a teammate (through the API, as the dashboard's team page would).
  const csrf = (await page.context().cookies()).find((c) => c.name === "vp_csrf")?.value ?? "";
  const invited = await page.request.post("/api/v1/organizations/current/invitations", {
    data: { email: teammate, role: "MANAGER" },
    headers: { "x-csrf-token": decodeURIComponent(csrf) },
  });
  expect(invited.status()).toBe(201);

  // The teammate opens the invitation signed out, and creates an account in that business.
  const mateContext = await browser.newContext();
  const mate = await mateContext.newPage();
  await mate.goto(await linkFor(teammate, "accept-invitation"));
  await mate.getByRole("link", { name: "Create one" }).click();
  await expect(mate.getByLabel("Business name")).toHaveCount(0);
  await signUp(mate, teammate);
  await mate.waitForURL(/\/home/);
  await expect(mate.getByText("Masala House").first()).toBeVisible();
  await mateContext.close();

  // The owner forgets their password.
  await page.goto("/sign-in");
  await page.context().clearCookies();
  await page.goto("/sign-in");
  await page.getByRole("link", { name: "Forgot password?" }).click();
  await expect(page.getByRole("heading", { name: "Reset your password" })).toBeVisible();
  await page.getByLabel("Email").fill(owner);
  await page.getByRole("button", { name: "Send reset link" }).click();
  await expect(page.getByRole("heading", { name: "Check your email" })).toBeVisible();

  await page.goto(await linkFor(owner, "reset-password"));
  await page.getByLabel("New password", { exact: true }).fill("a-brand-new-password-2");
  await page.getByLabel("New password again").fill("not-the-same-password");
  await page.getByRole("button", { name: "Change password" }).click();
  await expect(page.getByText("The two passwords don't match.")).toBeVisible();
  await page.getByLabel("New password again").fill("a-brand-new-password-2");
  await page.getByRole("button", { name: "Change password" }).click();
  await expect(page.getByRole("heading", { name: "Password changed" })).toBeVisible();

  // The old password no longer works; the new one does.
  await page.getByRole("link", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Welcome back" })).toBeVisible();
  await page.getByLabel("Email").fill(owner);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(alert(page, "Email or password is incorrect")).toBeVisible();
  await page.getByLabel("Password").fill("a-brand-new-password-2");
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.waitForURL(/\/home/);
});

test("an email link without its token says so", async ({ page }) => {
  await page.goto("/reset-password");
  await expect(alert(page, "This link is incomplete")).toBeVisible();
  await expect(page.getByRole("button", { name: "Change password" })).toBeDisabled();
});
