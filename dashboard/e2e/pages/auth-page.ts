import { expect, type Page } from "@playwright/test";
import { BasePage } from "./base-page";

export class AuthPage extends BasePage {
  constructor(page: Page) {
    super(page);
  }

  async gotoLogin(): Promise<void> {
    await this.gotoPath("/login");
    await expect(
      this.page.getByRole("heading", { name: /Sign in to DaeMon Studio/i })
    ).toBeVisible();
  }

  async gotoSignup(): Promise<void> {
    await this.gotoPath("/signup");
    await expect(
      this.page.getByRole("heading", { name: /Create your DaeMon account/i })
    ).toBeVisible();
  }

  async submitLogin(email: string, password: string): Promise<void> {
    await this.page.locator("#login-email").fill(email);
    await this.page.locator("#login-password").fill(password);
    await this.page
      .getByRole("main")
      .getByRole("button", { name: /^Sign In$/i })
      .click();
  }

  async openAndCloseForgotPassword(email: string): Promise<void> {
    await this.page.getByRole("button", { name: /Forgot password\?/i }).click();
    await expect(
      this.page.getByRole("heading", { name: /Reset your password/i })
    ).toBeVisible();
    await this.page.locator("#forgot-email").fill(email);
    await expect(
      this.page.getByRole("button", { name: /Send 6-Digit Reset Code/i })
    ).toBeVisible();
    await this.page.getByRole("button", { name: /Back to Sign In/i }).click();
    await expect(
      this.page.getByRole("heading", { name: /Sign in to DaeMon Studio/i })
    ).toBeVisible();
  }

  async attemptSignupWithWeakPassword(
    firstName: string,
    lastName: string,
    email: string,
    weakPassword: string
  ): Promise<void> {
    await this.page.locator("#signup-first-name").fill(firstName);
    await this.page.locator("#signup-last-name").fill(lastName);
    await this.page.locator("#signup-email").fill(email);
    await this.page.locator("#signup-password").fill(weakPassword);
    await this.page.locator("#signup-confirm-password").fill(weakPassword);
    await this.page
      .getByRole("button", { name: /Continue & Send Email OTP/i })
      .click();
  }
}
