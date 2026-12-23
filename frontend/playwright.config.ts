import { randomBytes, randomUUID } from "node:crypto";
import { defineConfig, devices } from "@playwright/test";

const port = 8010;

// The site's operator for this run, and the key for their codes. Test values, made again each time; the workers
// inherit them from here.
process.env.E2E_OPERATOR_EMAIL ??= `operator-${randomUUID()}@example.com`;
process.env.E2E_OPERATOR_KEY ??= Array.from(randomBytes(32), (byte) => "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"[byte % 32]).join("");

/** The built site, the real API, PostgreSQL and Redis. Claude and email are the labelled mocks. */
export default defineConfig({
  testDir: "e2e",
  forbidOnly: !!process.env.CI,
  reporter: "list",
  use: { ...devices["Desktop Chrome"], baseURL: `http://127.0.0.1:${port}`, screenshot: "only-on-failure" },
  webServer: {
    command: "npm run build && cd ../backend && uv run python -m tests.serve",
    env: {
      PORT: String(port),
      PLATFORM_ADMIN_EMAIL: process.env.E2E_OPERATOR_EMAIL,
      PLATFORM_ADMIN_CODE_KEY: process.env.E2E_OPERATOR_KEY,
    },
    url: `http://127.0.0.1:${port}/api/v1/health/ready`,
    timeout: 120_000,
    stdout: "ignore",
  },
});
