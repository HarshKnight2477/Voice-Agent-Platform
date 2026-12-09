import { createHmac } from "node:crypto";
import { expect, newBusiness, PASSWORD, test } from "./account";

/** The code an authenticator app would show (RFC 6238), `offset` steps of 30 s from now. */
function totp(key: string, offset = 0): string {
  const alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567";
  let bits = "";
  for (const ch of key) bits += alphabet.indexOf(ch).toString(2).padStart(5, "0");
  const bytes = Buffer.from(bits.match(/.{8}/g)!.map((b) => parseInt(b, 2)));
  const step = Buffer.alloc(8);
  step.writeBigUInt64BE(BigInt(Math.floor(Date.now() / 30000) + offset));
  const digest = createHmac("sha1", bytes).update(step).digest();
  const at = digest[digest.length - 1] & 0x0f;
  return String((digest.readUInt32BE(at) & 0x7fffffff) % 1_000_000).padStart(6, "0");
}

test("turn on two-step sign-in, then sign in with the app and with a backup code", async ({ page }) => {
  const email = await newBusiness(page, "Meera Rao", "Rao Dental");
  await page.goto("/account");
  await page.getByRole("button", { name: "Turn on" }).click();
  await page.getByLabel("Your password").fill(PASSWORD);
  await page.getByRole("button", { name: "Continue" }).click();
  const key = (await page.getByLabel("Setup key").innerText()).replace(/\s/g, "");
  expect(key).toHaveLength(32);
  await page.getByLabel("Code from the app").fill(totp(key));
  await page.getByRole("button", { name: "Turn on" }).click();
  const codes = (await page.getByRole("list", { name: "Backup codes" }).innerText()).split(/\s+/).filter(Boolean);
  expect(codes).toHaveLength(10);
  await page.getByLabel("I have saved my backup codes").check();
  await page.getByRole("button", { name: "Done" }).click();
  await expect(page.getByText("10 of 10 backup codes left")).toBeVisible();

  // Signing in: the password, then the code.
  await page.getByRole("button", { name: "Sign out" }).first().click();
  await page.waitForURL(/sign-in/);
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Enter your code" })).toBeVisible();
  await page.getByLabel("Code").fill("000000" === totp(key, 1) ? "111111" : "000000");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByText("That code isn't right")).toBeVisible();
  await page.getByLabel("Code").fill(totp(key, 1));
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.waitForURL(/\/home/);

  // Lost phone: a backup code.
  await page.getByRole("button", { name: "Sign out" }).first().click();
  await page.waitForURL(/sign-in/);
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.getByRole("button", { name: /Use a backup code/ }).click();
  await page.getByLabel("Backup code").fill(codes[0]);
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.waitForURL(/\/home/);
  await page.goto("/account");
  await expect(page.getByText("9 of 10 backup codes left")).toBeVisible();
});
