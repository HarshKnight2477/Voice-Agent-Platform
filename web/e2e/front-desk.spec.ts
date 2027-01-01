import { expect, newBusiness, test } from "./account";

test("a clinic sets its hours and doctors, and runs its day from the dashboard", async ({ page }) => {
  await newBusiness(page, "Dr Meera Rao", "Rao Clinic");
  await page.getByText("Clinic Scheduler").first().click();
  await page.getByRole("button", { name: "Continue" }).click();
  await page.waitForURL(/\/setup/);

  await page.getByRole("button", { name: "Monday to Saturday, 9 am to 6 pm" }).click();
  await page.getByRole("button", { name: "Add a person" }).click();
  await page.getByLabel("Name", { exact: true }).fill("Dr. Rao");
  await page.getByRole("button", { name: "Save doctors" }).click();
  await expect(page.getByRole("button", { name: "Save doctors" })).toBeHidden();

  await page.getByRole("button", { name: /Publish/ }).click();
  await expect(page.getByText("Worth finishing first")).toBeVisible();
  await expect(page.getByText(/No phone number: nobody can call it yet/)).toBeVisible();
  await expect(page.getByText(/Opening hours aren't set/)).toBeHidden();
  await page.getByRole("button", { name: "Publish agent" }).click();
  await expect(page.getByText("Published, no phone number yet")).toBeVisible();

  await page.goto("/home");
  await expect(page.getByRole("heading", { name: /Dr Meera$/ })).toBeVisible();
  await expect(page.getByText(/callers can't reach it yet/)).toBeVisible();

  await page.goto("/bookings");
  await page.getByRole("button", { name: "Add booking" }).click();
  const add = page.getByRole("form", { name: "Add a booking" });
  await add.getByLabel("Name").fill("Asha Nair");
  await add.getByLabel("Time").fill("11:00");
  await add.getByRole("button", { name: "Add booking" }).click();
  await expect(page.getByText("Asha Nair").first()).toBeVisible();

  await page.getByRole("button", { name: "Add booking" }).click();
  await add.getByLabel("Name").fill("Ravi");
  await add.getByLabel("Time").fill("11:15");
  await add.getByRole("button", { name: "Add booking" }).click();
  await expect(page.getByText("Dr. Rao already has Asha Nair at 11:00.")).toBeVisible();
  await add.getByRole("button", { name: "Close" }).click();

  await page.getByRole("button", { name: "Block time" }).click();
  const block = page.getByRole("form", { name: "Block time" });
  await block.getByLabel("Time").fill("14:00");
  await block.getByLabel("Reason").fill("Staff meeting");
  await block.getByRole("button", { name: "Block this time" }).click();
  await expect(page.getByText("Staff meeting").first()).toBeVisible();

  await page.getByRole("tab", { name: "List" }).click();
  const row = page.getByRole("listitem").filter({ hasText: "Asha Nair" }).last();
  await row.getByRole("button", { name: "Move" }).click();
  await row.getByLabel("New time").fill("12:30");
  await row.getByRole("button", { name: "Move", exact: true }).last().click();
  await expect(row.getByText("12:30")).toBeVisible();

  await page.goto("/messages");
  await expect(page.getByText("No new messages")).toBeVisible();

  await page.goto("/team");
  await page.getByLabel("Invite by email").fill(`desk-${Date.now()}@example.com`);
  await page.getByRole("button", { name: "Invite" }).click();
  await expect(page.getByText("Invited, not joined yet")).toBeVisible();

  await page.goto("/phone-numbers");
  await expect(page.getByText("How to connect your number")).toBeVisible();
});
