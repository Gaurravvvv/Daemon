import { expect, test } from "@playwright/test";
import { AuthPage } from "./pages/auth-page";
import { BasePage } from "./pages/base-page";
import {
  createSeededE2EUser,
  deleteSeededE2EUser,
  type SeededE2EUser,
} from "./helpers/seed-e2e-user";

test.describe("DaeMon Studio E2E Smoke Suite", () => {
  let testUser: SeededE2EUser | null = null;

  test.beforeAll(() => {
    testUser = createSeededE2EUser();
  });

  test.afterAll(() => {
    if (testUser) {
      deleteSeededE2EUser(testUser.userId);
    }
  });

  test("landing page loads without hydration errors and renders hero actions", async ({
    page,
  }) => {
    const base = new BasePage(page);
    await base.gotoPath("/");

    await expect(
      page.getByRole("heading", {
        name: /Distributed AI & Data Compute, Orchestrated\./i,
      })
    ).toBeVisible();
    await expect(
      page.getByRole("button", { name: /Launch Orchestrator/i })
    ).toBeVisible();
    await expect(
      page.getByRole("button", { name: /Join as Worker/i })
    ).toBeVisible();

    base.assertNoRuntimeErrors();
  });

  test("signup enforces client password complexity rules before OTP request", async ({
    page,
  }) => {
    const auth = new AuthPage(page);
    await auth.gotoSignup();

    await auth.attemptSignupWithWeakPassword(
      "Test",
      "User",
      "weakcheck@example.com",
      "weakpass"
    );

    await expect(page.getByText(/uppercase|symbol|number/i).first()).toBeVisible();
    await expect(page).toHaveURL(/\/signup/);
    auth.assertNoRuntimeErrors();
  });

  test("login, forgot-password toggle, authenticated studio routes, and sign out", async ({
    page,
  }) => {
    if (!testUser) {
      throw new Error("Seeded E2E user was not initialized.");
    }

    const auth = new AuthPage(page);
    await auth.gotoLogin();

    // Verify inline 2-step Forgot Password view opens and returns cleanly
    await auth.openAndCloseForgotPassword(testUser.email);

    // Real JWT login against live orchestrator-api + MongoDB
    await auth.submitLogin(testUser.email, testUser.password);
    await page.waitForURL(/\/orchestrator$/);

    await expect(
      page.getByRole("heading", { name: /Orchestrator Console/i })
    ).toBeVisible();

    // Cluster Nodes Explorer & 20-node Force Constellation Visualizer
    await auth.gotoPath("/orchestrator/nodes");
    await expect(
      page.getByRole("heading", { name: /Cluster Nodes Explorer/i })
    ).toBeVisible();

    await auth.gotoPath("/orchestrator/nodes/demo-cluster-20n");
    await expect(page.locator("canvas").first()).toBeVisible();

    // Worker Compute Pool view
    await auth.gotoPath("/worker");
    await expect(
      page.getByRole("heading", { name: /Worker Compute Pool/i })
    ).toBeVisible();

    // Profile & Sign Out cleanup
    await auth.gotoPath("/profile");
    await expect(
      page.getByRole("heading", { name: /Profile & Account Studio/i })
    ).toBeVisible();
    await expect(
      page.getByRole("banner").getByText("Account Studio", { exact: true })
    ).toBeVisible();
    await expect(page.getByText(testUser.email)).toBeVisible();

    await page
      .getByRole("main")
      .getByRole("button", { name: /Sign Out/i })
      .click();
    await page.waitForURL(/\/login/);

    const storedToken = await page.evaluate(() =>
      window.localStorage.getItem("daemon_jwt_token")
    );
    expect(storedToken).toBeNull();

    auth.assertNoRuntimeErrors();
  });

  test("unauthenticated studio routes redirect to login with redirect param and Deploy Modal switches compute modes cleanly", async ({
    page,
  }) => {
    if (!testUser) {
      throw new Error("Seeded E2E user was not initialized.");
    }

    const auth = new AuthPage(page);
    await auth.gotoPath("/orchestrator");
    await page.waitForURL(/\/login\?redirect=%2Forchestrator/);

    await auth.submitLogin(testUser.email, testUser.password);
    await page.waitForURL(/\/orchestrator$/);

    await page.getByRole("button", { name: /Deploy New Job/i }).click();
    await expect(
      page.getByRole("heading", { name: /Deploy Compute Workload/i })
    ).toBeVisible();

    await page.getByRole("button", { name: /Image Processing/i }).click();
    await page.getByRole("button", { name: /Advanced Settings/i }).click();
    await expect(page.getByText("GPU Only (CUDA)")).toBeVisible();

    await page.getByRole("button", { name: /CSV Cleaning/i }).click();
    await expect(page.getByText("CPU Only").first()).toBeVisible();

    await page.getByRole("button", { name: /Cancel/i }).click();
    await expect(
      page.getByRole("heading", { name: /Deploy Compute Workload/i })
    ).toBeHidden();

    auth.assertNoRuntimeErrors();
  });
});
