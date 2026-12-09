import { readFileSync } from "node:fs";
import { expect, test as base, type Page } from "@playwright/test";

// Links are read from wherever the API sends email in this environment (E2E_MAILBOX):
// the dev API's log by default, or the mail catcher's output when rehearsing the hosted stack.
const MAILBOX = process.env.E2E_MAILBOX ?? "../.e2e/api.log";
export const PASSWORD = "a-long-e2e-password-1";

/** The newest link to /{path}?token= sent to this address, as a path on this site. */
export async function linkFor(to: string, path: string): Promise<string> {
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

/** A new account with a confirmed address, on the page a new business starts with. */
export async function newBusiness(page: Page, person: string, business: string): Promise<string> {
  const email = `e2e-${Date.now()}@example.com`;
  await page.goto("/sign-up");
  await page.getByLabel("Your name").fill(person);
  await page.getByLabel("Business name").fill(business);
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Create account" }).click();
  await page.waitForURL(/\/agents\/new/);
  await page.goto(await linkFor(email, "verify-email"));
  await expect(page.getByRole("heading", { name: "Email confirmed" })).toBeVisible();
  await page.goto("/agents/new");
  return email;
}

/** Fails a test when a page tried something its Content-Security-Policy doesn't allow. */
export const test = base.extend({
  page: async ({ page }, run) => {
    const refused: string[] = [];
    page.on("console", (m) => {
      if (m.text().includes("Content Security Policy")) refused.push(m.text());
    });
    await run(page);
    expect(refused).toEqual([]);
  },
});
export { expect };
