import { expect, newBusiness, test } from "./account";

test("a new business creates, sets up and publishes an agent", async ({ page }) => {
  await newBusiness(page, "E2E Owner", "Glow Salon");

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
      await page.getByRole("radio").first().check();
      await expect(page.getByText("Ananya")).toBeVisible(); // speaks English too, with an Indian accent
    }
    if (title === "Capabilities") {
      await expect(page.getByRole("heading", { name: "Step-by-step flows" })).toBeVisible();
    }
  }
  await expect(page.getByText("All changes saved")).toBeVisible();
  await page.getByRole("button", { name: "Publish agent" }).click();

  await expect(page.getByRole("heading", { name: "Salon & Spa Booking", level: 1 })).toBeVisible();
  await expect(page.getByText("Version 1")).toBeVisible();
  await expect(page.getByText("Published, no phone number yet")).toBeVisible();

  // The saved draft kept the wizard's choices.
  await page.getByRole("tab", { name: "Settings" }).click();
  await expect(page.getByRole("checkbox", { name: "Saturday" })).toBeChecked();
});

test("signed-out visitors are sent to sign in", async ({ page }) => {
  await page.goto("/agents");
  await expect(page).toHaveURL(/sign-in/);
});
