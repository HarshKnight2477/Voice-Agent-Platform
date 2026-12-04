import { expect, test } from "@playwright/test";

test("analytics shows a new business an empty period, and the filters work", async ({ page }) => {
  await page.goto("/sign-up");
  await page.getByLabel("Your name").fill("Numbers Person");
  await page.getByLabel("Business name").fill("Count Cafe");
  await page.getByLabel("Email").fill(`e2e-analytics-${Date.now()}@example.com`);
  await page.getByLabel("Password").fill("a-long-e2e-password-1");
  await page.getByRole("button", { name: "Create account" }).click();
  await page.waitForURL((u) => !u.pathname.includes("sign-up"));

  await page.goto("/home");
  await expect(page.getByText("Calls today")).toBeVisible();
  await page.getByRole("link", { name: "Analytics" }).first().click();
  await expect(page.getByRole("heading", { name: "Analytics", level: 1 })).toBeVisible();
  await expect(page.getByText("No calls in this period")).toBeVisible();
  await page.getByLabel("Period").selectOption("7");
  await expect(page.getByText("No calls in this period")).toBeVisible();
  await expect(page.getByText(/Days are in /)).toBeVisible();
});
