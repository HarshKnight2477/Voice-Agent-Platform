import { expect, test } from "@playwright/test";

test("a new business creates, sets up and publishes an agent", async ({ page }) => {
  const email = `e2e-${Date.now()}@example.com`;
  await page.goto("/sign-up");
  await page.getByLabel("Your name").fill("E2E Owner");
  await page.getByLabel("Business name").fill("Glow Salon");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill("a-long-e2e-password-1");
  await page.getByRole("button", { name: "Create account" }).click();

  // A new business goes straight to picking a template.
  await expect(page.getByRole("heading", { name: "What kind of business is it for?" })).toBeVisible();

  await page.getByText("Salon & Spa Booking").click();
  await page.getByRole("button", { name: "Continue" }).click();
  await page.waitForURL(/\/setup\?step=0/);
  await expect(page.getByRole("heading", { name: "Business", level: 1, exact: true })).toBeVisible();
  await expect(page.getByLabel("Business name")).toHaveValue("Glow Salon");
  await page.getByRole("checkbox", { name: "Saturday" }).check();

  const expected = ["Purpose", "Personality", "Voice", "Knowledge", "Capabilities", "Business rules", "Human handoff", "Phone number", "Test", "Publish"];
  for (const title of expected) {
    await page.getByRole("button", { name: "Next", exact: true }).click();
    await expect(page.getByRole("heading", { name: title, level: 1, exact: true })).toBeVisible();
    if (title === "Voice") {
      await expect(page.getByText("Ananya")).toBeVisible(); // Hindi voices offered
      await page.getByRole("radio").first().check();
    }
    if (title === "Capabilities") {
      await expect(page.getByRole("heading", { name: "Step-by-step flows" })).toBeVisible();
    }
  }
  await expect(page.getByText("All changes saved")).toBeVisible();
  await page.getByRole("button", { name: "Publish agent" }).click();

  await expect(page.getByRole("heading", { name: "Salon & Spa Booking", level: 1 })).toBeVisible();
  await expect(page.getByText("Version 1")).toBeVisible();
  await expect(page.getByText("Live").first()).toBeVisible();

  // The saved draft kept the wizard's choices.
  await page.getByRole("tab", { name: "Settings" }).click();
  await expect(page.getByRole("checkbox", { name: "Saturday" })).toBeChecked();
});

test("signed-out visitors are sent to sign in", async ({ page }) => {
  await page.goto("/agents");
  await expect(page).toHaveURL(/sign-in/);
});
