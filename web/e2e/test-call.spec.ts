import { expect, test } from "@playwright/test";

// A real browser call to a local agent: fake microphone, real LiveKit room, real agent.
// Needs the agent worker and voice services running (see README).
test.use({
  launchOptions: { args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"] },
  permissions: ["microphone"],
});

test("a test call connects and shows the agent's greeting as captions", async ({ page }) => {
  test.setTimeout(120_000);
  const email = `e2e-call-${Date.now()}@example.com`;
  await page.goto("/sign-up");
  await page.getByLabel("Your name").fill("Call Tester");
  await page.getByLabel("Business name").fill("Chai Point");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill("a-long-e2e-password-1");
  await page.getByRole("button", { name: "Create account" }).click();

  // Sign-up lands on the template picker.
  await page.getByText("Restaurant Receptionist").click();
  await page.getByRole("button", { name: "Continue" }).click();
  await page.waitForURL(/\/setup\?step=0/);
  await expect(page.getByRole("heading", { name: "Business", level: 1, exact: true })).toBeVisible();
  await page.goto(page.url().replace(/step=\d+/, "step=9"));
  await page.getByRole("button", { name: "Prepare a test" }).click();
  await page.getByRole("button", { name: "Start test call" }).click();

  await expect(page.getByText("Listening", { exact: false }).or(page.getByText("Agent is speaking"))).toBeVisible({
    timeout: 30_000,
  });
  const transcript = page.getByRole("list", { name: "Transcript" });
  await expect(transcript).toContainText("AI assistant", { timeout: 60_000 });
  await page.getByRole("button", { name: "Hang up" }).click();
  await expect(page.getByText("Call ended")).toBeVisible();

  // The call shows up in the call history and its inspector shows what happened.
  await page.getByRole("link", { name: "Calls" }).first().click();
  await page.getByLabel("Type").selectOption("test");
  const row = page.getByRole("link", { name: /Test call/ }).first();
  await expect(row).toBeVisible();
  await page.getByLabel("Result").selectOption("task_completed");
  await expect(page.getByText("No calls match these filters")).toBeVisible();
  await page.getByLabel("Result").selectOption("");
  await page.getByRole("link", { name: /Test call/ }).first().click();
  await expect(page.getByRole("heading", { name: "Test call", level: 1 })).toBeVisible();
  await expect(page.getByText("Greeting played")).toBeVisible();
  await expect(page.getByText(/AI assistant/).first()).toBeVisible();
  // What the call used, worked out when it ended; the local stack costs nothing.
  const usage = page.getByRole("list", { name: "Usage" });
  await expect(usage).toContainText("Agent time", { timeout: 15_000 });
  await expect(usage).toContainText("Agent voice");
  await expect(page.getByText("Cost", { exact: true })).toBeVisible();
  await page.getByRole("link", { name: "All calls" }).click();
  await expect(page.getByRole("heading", { name: "Calls", level: 1 })).toBeVisible();
});
