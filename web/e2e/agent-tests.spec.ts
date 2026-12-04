import { expect, test } from "@playwright/test";

// Scripted test calls against a saved version, run by the API's test runner on the local model.
test("a business adds suggested tests, writes its own, and runs them against a version", async ({ page }) => {
  test.setTimeout(420_000);
  await page.goto("/sign-up");
  await page.getByLabel("Your name").fill("Test Writer");
  await page.getByLabel("Business name").fill("Dosa Corner");
  await page.getByLabel("Email").fill(`e2e-tests-${Date.now()}@example.com`);
  await page.getByLabel("Password").fill("a-long-e2e-password-1");
  await page.getByRole("button", { name: "Create account" }).click();

  await page.getByText("Restaurant Receptionist").click();
  await page.getByRole("button", { name: "Continue" }).click();
  await page.waitForURL(/\/setup\?step=0/);
  // The last setup step saves a version to test.
  await page.goto(page.url().replace(/step=\d+/, "step=9"));
  await page.getByRole("button", { name: "Prepare a test" }).click();
  await expect(page.getByRole("button", { name: "Start test call" })).toBeVisible({ timeout: 30_000 });

  await page.goto(page.url().replace(/\/setup\?.*$/, ""));
  await page.getByRole("tab", { name: "Tests" }).click();
  await expect(page.getByText("No tests yet")).toBeVisible();
  await page.getByRole("button", { name: "Add suggested tests" }).first().click();
  const tests = page.getByRole("list", { name: "Tests" });
  await expect(tests).toContainText("Question about opening hours");
  const suggested = await tests.getByRole("listitem").count();
  expect(suggested).toBeGreaterThanOrEqual(2);

  // Adding them again doesn't duplicate them.
  await page.getByRole("button", { name: "Add suggested tests" }).click();
  await expect(page.getByText("The suggested tests are already here.")).toBeVisible();

  // A test of the business's own.
  await page.getByRole("button", { name: "New test" }).click();
  const form = page.getByRole("form", { name: "New test" });
  await form.getByRole("button", { name: "Add test" }).click();
  await expect(form.getByRole("alert")).toHaveText("Give the test a name.");
  await form.getByLabel("Name").fill("Asks where they are");
  await form.getByLabel("What the caller says").fill("Hello, where are you located?\nThanks, bye");
  await form.getByLabel("The call should end as").selectOption("answered");
  await form.getByLabel("Must never say (optional)").fill("one moment");
  await form.getByRole("button", { name: "Add test" }).click();
  await expect(tests).toContainText("Asks where they are");
  await expect(tests).toContainText(/ends as question answered; never says "one moment"/);

  // Edit it; deleting asks first.
  await page.getByRole("button", { name: "Edit Asks where they are" }).click();
  await page.getByRole("form", { name: "Edit Asks where they are" }).getByLabel("Name").fill("Asks for the address");
  await page.getByRole("button", { name: "Save test" }).click();
  await expect(tests).toContainText("Asks for the address");
  await page.getByRole("button", { name: "Delete Asks for the address" }).click();
  await page.getByRole("button", { name: "Keep" }).click();
  await expect(tests).toContainText("Asks for the address");

  // Run every test against the newest version and wait for the results.
  await page.getByRole("button", { name: "Run all tests" }).click();
  const results = page.getByRole("region", { name: "Test results" });
  await expect(results).toContainText("Results for version 1");
  await expect(results.getByText(/^(All passed|Some failed)$/)).toBeVisible({ timeout: 360_000 });
  await expect(results).toContainText(new RegExp(`of ${suggested + 1} passed`));
  // Each test opens to show its checks and the conversation (failed ones start open).
  const checks = results.getByRole("list", { name: "Checks for Question about opening hours" });
  if (!(await checks.isVisible())) await results.getByText("Question about opening hours").click();
  await expect(checks).toContainText("Short replies (at most 35 words)");
  await expect(checks).toContainText("Call ends as: answered");

  // The version list shows how its tests went.
  await page.getByRole("tab", { name: "Overview" }).click();
  await expect(page.getByText(/Tests: \d+ of \d+ passed/)).toBeVisible();
});
