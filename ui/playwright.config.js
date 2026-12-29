import { defineConfig } from "@playwright/test";

// Windows has Edge, so nothing is downloaded there. Elsewhere: npx playwright install chromium.
const channel = process.env.BROWSER_CHANNEL ?? (process.platform === "win32" ? "msedge" : undefined);

export default defineConfig({
  testDir: "e2e",
  timeout: 45_000,
  expect: { timeout: 12_000 },
  workers: 4,
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  reporter: "list",
  use: { channel, locale: "ru-RU", trace: "retain-on-failure" },
});
