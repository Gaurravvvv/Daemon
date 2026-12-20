import { defineConfig, devices } from "@playwright/test";
import path from "node:path";

const BASE_URL = process.env.E2E_BASE_URL || "http://localhost:5555";
const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";
const REPO_ROOT = path.resolve(__dirname, "..");
const ORCH_DIR = path.join(REPO_ROOT, "orchestrator");
const PYTHON_BIN =
  process.platform === "win32"
    ? path.join(REPO_ROOT, "venv", "Scripts", "python.exe")
    : path.join(REPO_ROOT, "venv", "bin", "python");

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: false,
  workers: 1,
  retries: process.env.CI ? 1 : 0,
  timeout: 45_000,
  expect: {
    timeout: 12_000,
  },
  reporter: [["list"], ["html", { open: "never" }]],
  use: {
    baseURL: BASE_URL,
    trace: "on-first-retry",
    screenshot: "only-on-failure",
  },
  projects: [
    {
      name: "chromium",
      use: { ...devices["Desktop Chrome"] },
    },
  ],
  webServer: [
    {
      command: `"${PYTHON_BIN}" api_main.py`,
      cwd: ORCH_DIR,
      url: `${API_URL.replace(/\/+$/, "")}/readyz`,
      reuseExistingServer: !process.env.CI,
      timeout: 60_000,
    },
    {
      command: "npm run dev -- -p 5555",
      url: BASE_URL,
      reuseExistingServer: !process.env.CI,
      timeout: 120_000,
      env: {
        NEXT_PUBLIC_API_URL: API_URL,
      },
    },
  ],
});
