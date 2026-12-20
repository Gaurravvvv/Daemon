import { expect, type Page } from "@playwright/test";

export class BasePage {
  readonly page: Page;
  private readonly errors: string[] = [];
  private listenersAttached = false;

  constructor(page: Page) {
    this.page = page;
  }

  attachRuntimeMonitors(): void {
    if (this.listenersAttached) {
      return;
    }
    this.listenersAttached = true;

    this.page.on("pageerror", (err) => {
      this.errors.push(`pageerror: ${err.message}`);
    });

    this.page.on("console", (msg) => {
      if (msg.type() === "error") {
        this.errors.push(`console.error: ${msg.text()}`);
      }
    });

    this.page.on("response", (res) => {
      if (res.status() >= 500 || res.status() === 404) {
        this.errors.push(`HTTP ${res.status()} on ${res.url()}`);
      }
    });

    this.page.on("requestfailed", (req) => {
      const errorText = req.failure()?.errorText || "";
      // Ignore Next.js router link prefetch cancellations during fast route transitions
      if (errorText.includes("ERR_ABORTED")) {
        return;
      }
      this.errors.push(`requestfailed (${errorText}): ${req.url()}`);
    });
  }

  async gotoPath(path: string): Promise<void> {
    this.attachRuntimeMonitors();
    await this.page.goto(path, { waitUntil: "domcontentloaded" });
  }

  assertNoRuntimeErrors(): void {
    expect(
      this.errors,
      `Unexpected browser/network errors:\n${this.errors.join("\n")}`
    ).toEqual([]);
  }
}
