import { defineConfig } from "@playwright/test";

const PORT = 3100;

export default defineConfig({
  testDir: "./tests",
  timeout: 30_000,
  use: { baseURL: `http://localhost:${PORT}`, headless: true },
  projects: [{ name: "chromium", use: { browserName: "chromium", channel: "chromium-headless-shell" } }],
  webServer: {
    command: `npm run build && npm run start -- -p ${PORT}`,
    url: `http://localhost:${PORT}`,
    timeout: 180_000,
    reuseExistingServer: true,
    env: { NEXT_PUBLIC_API_BASE_URL: "http://localhost:8000", NEXT_TELEMETRY_DISABLED: "1" },
  },
});
