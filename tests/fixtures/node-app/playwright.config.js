import { defineConfig } from "@playwright/test";

// The browser project uses the Chrome already installed on the machine, so no
// browser is downloaded.
export default defineConfig({
  testDir: "e2e",
  retries: 0,
  workers: 1,
  use: { baseURL: "http://127.0.0.1:4317" },
  webServer: { command: "node src/server.js 4317", url: "http://127.0.0.1:4317/health", reuseExistingServer: false },
  projects: [
    { name: "chromium", testMatch: /\.browser\.spec\.js$/, use: { channel: "chrome" } },
    { name: "api", testMatch: /\.api\.spec\.js$/ },
  ],
});
