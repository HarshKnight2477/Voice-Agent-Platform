import { expect, newBusiness, test } from "./account";

test("a business connects its booking calendar and test outbox, then sees its bookings page", async ({ page }) => {
  await newBusiness(page, "Integrations Owner", "Spice Route");

  await page.getByRole("link", { name: "Integrations" }).first().click();
  await expect(page.getByRole("heading", { name: "Integrations", level: 1 })).toBeVisible();

  // Built-in calendar: the form is generated from the provider's settings, with defaults.
  const calendar = page.getByRole("region", { name: "Bookings" });
  await calendar.locator("div", { hasText: "Built-in booking calendar" }).getByRole("button", { name: "Connect" }).first().click();
  await expect(page.getByLabel(/Seats per time slot/)).toHaveValue("40");
  await page.getByLabel(/Seats per time slot/).fill("24");
  await page.locator("form").getByRole("button", { name: "Connect", exact: true }).click();
  const connected = page.getByRole("region", { name: "Connected" });
  await expect(connected.getByRole("heading", { name: "Built-in booking calendar" })).toBeVisible();

  // Settings can be changed later.
  await connected.getByRole("button", { name: "Settings" }).click();
  await expect(page.getByLabel(/Seats per time slot/)).toHaveValue("24");
  await page.getByRole("button", { name: "Save settings" }).click();

  // Test outbox for confirmations, then pause and resume it.
  const confirmations = page.getByRole("region", { name: "Confirmations" });
  await confirmations.locator("div", { hasText: "Test outbox" }).getByRole("button", { name: "Connect" }).first().click();
  await page.locator("form").getByRole("button", { name: "Connect", exact: true }).click();
  const outbox = connected.locator("div.rounded-xl", { hasText: "Test outbox" });
  await expect(outbox.getByText("Connected", { exact: true })).toBeVisible();
  await outbox.getByRole("button", { name: "Pause" }).click();
  await expect(outbox.getByText("Paused")).toBeVisible();
  await outbox.getByRole("button", { name: "Resume" }).click();
  await expect(outbox.getByText("Connected", { exact: true })).toBeVisible();
  await outbox.getByRole("button", { name: "Check connection" }).click();
  await expect(outbox.getByText(/checked/)).toBeVisible();

  // MCP: the address must be https before anything is fetched.
  await page
    .locator("div.rounded-xl", { has: page.getByRole("heading", { name: "MCP server" }) })
    .getByRole("button", { name: "Connect" })
    .click();
  await expect(page.getByRole("button", { name: "Find tools" })).toBeVisible();

  await page.getByRole("link", { name: "Bookings" }).first().click();
  await expect(page.getByRole("heading", { name: "Bookings", level: 1 })).toBeVisible();
  // It opens on the day calendar; the list is one click away.
  await expect(page.getByRole("group", { name: "Day" })).toBeVisible();
  await page.getByRole("tab", { name: "List" }).or(page.getByRole("button", { name: "List" })).click();
  await expect(page.getByText("No bookings in this period")).toBeVisible();
});
