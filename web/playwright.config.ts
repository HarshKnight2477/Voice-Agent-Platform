import { defineConfig } from "@playwright/test";

// Runs against the local dev servers (web on :3000, API on :8000) started separately.
// Uses the installed Microsoft Edge, so no browser download is needed.
export default defineConfig({
  testDir: "./e2e",
  timeout: 90_000,
  use: {
    baseURL: process.env.WEB_URL ?? "http://localhost:3000",
    channel: process.env.PW_CHANNEL ?? "msedge",
    trace: "off",
  },
});
