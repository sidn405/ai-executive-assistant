import { defineConfig, devices } from "@playwright/test";

const port = 8010;

/** The built site, the real API, PostgreSQL and Redis. Claude and email are the labelled mocks. */
export default defineConfig({
  testDir: "e2e",
  forbidOnly: !!process.env.CI,
  reporter: "list",
  use: { ...devices["Desktop Chrome"], baseURL: `http://127.0.0.1:${port}`, screenshot: "only-on-failure" },
  webServer: {
    command: "npm run build && cd ../backend && uv run python -m tests.serve",
    env: { PORT: String(port) },
    url: `http://127.0.0.1:${port}/api/v1/health/ready`,
    timeout: 120_000,
    stdout: "ignore",
  },
});
