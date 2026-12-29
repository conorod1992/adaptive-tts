import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "./tests_browser",
  timeout: 30_000,
  use: {
    baseURL: "http://127.0.0.1:18123",
    browserName: "chromium",
    headless: true,
  },
  webServer: {
    command: "python -m http.server 18123 --bind 127.0.0.1",
    port: 18123,
    reuseExistingServer: false,
  },
});
