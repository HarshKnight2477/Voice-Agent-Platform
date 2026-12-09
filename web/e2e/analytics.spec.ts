import { expect, newBusiness, test } from "./account";

test("analytics shows a new business an empty period, and the filters work", async ({ page }) => {
  await newBusiness(page, "Numbers Person", "Count Cafe");

  await page.goto("/home");
  await expect(page.getByText("Calls today")).toBeVisible();
  await page.getByRole("link", { name: "Analytics" }).first().click();
  await expect(page.getByRole("heading", { name: "Analytics", level: 1 })).toBeVisible();
  await expect(page.getByText("No calls in this period")).toBeVisible();
  await page.getByLabel("Period").selectOption("7");
  await expect(page.getByText("No calls in this period")).toBeVisible();
  await expect(page.getByText(/Days are in /)).toBeVisible();
});
