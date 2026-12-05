import { readFileSync } from "node:fs";
import { expect, test, type Page } from "@playwright/test";

// The pages account emails link to: confirm email, invitation, forgot and reset password.
// Links are read from wherever the API sends email in this environment (E2E_MAILBOX):
// the dev API's log by default, or the mail catcher's output when rehearsing the hosted stack.
const MAILBOX = process.env.E2E_MAILBOX ?? "../.e2e/api.log";
const PASSWORD = "a-long-e2e-password-1";

/** The newest link to /{path}?token= sent to this address, as a path on this site. */
async function linkFor(to: string, path: string): Promise<string> {
  for (let attempt = 0; attempt < 20; attempt++) {
    // Undo quoted-printable line wrapping in raw emails.
    const text = readFileSync(MAILBOX, "utf8").replace(/=\r?\n/g, "").replace(/=3D/g, "=");
    let found: string | null = null;
    for (let at = text.indexOf(to); at !== -1; at = text.indexOf(to, at + 1)) {
      const rest = text.slice(at + to.length, at + 1200);
      const end = rest.search(/----- email -----|\[dev email\]/);
      const match = (end === -1 ? rest : rest.slice(0, end)).match(new RegExp(`https?://[^\\s"]+(/${path}\\?token=[^\\s"]+)`));
      if (match) found = match[1];
    }
    if (found) return found;
    await new Promise((r) => setTimeout(r, 500));
  }
  throw new Error(`no /${path} email for ${to} in ${MAILBOX}`);
}

// By text: Next.js also keeps an (empty) role="alert" route announcer on every page.
const alert = (page: Page, text: string) => page.getByRole("alert").filter({ hasText: text });

async function signUp(page: Page, email: string, business: string) {
  await page.getByLabel("Your name").fill("Email Tester");
  await page.getByLabel("Business name").fill(business);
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
  await page.goto(await linkFor(owner, "verify-email"));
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

  // The teammate opens the invitation signed out, creates an account, and is brought back.
  const mateContext = await browser.newContext();
  const mate = await mateContext.newPage();
  await mate.goto(await linkFor(teammate, "accept-invitation"));
  await mate.getByRole("link", { name: "Create one" }).click();
  await signUp(mate, teammate, "Teammate's own business");
  await mate.waitForURL(/\/accept-invitation\?token=/);
  await expect(mate.getByText(`signed in as ${teammate}`)).toBeVisible();
  await mate.getByRole("button", { name: "Accept invitation" }).click();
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
