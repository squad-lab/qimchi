import { readFileSync } from "node:fs";

import type { Page } from "@playwright/test";

import { expect, test } from "./coverage";
import { mockLiveHeatmapApi } from "./liveHeatmap";
import { mockSettingsApi } from "./settingsMock";

const RELEASE = (
  JSON.parse(readFileSync("package.json", "utf-8")) as { version: string }
).version.split("-")[0];

const flyout = (page: Page) => page.getByRole("dialog", { name: /^What's new in Qimchi/ });
const railButton = (page: Page) => page.getByRole("button", { name: "What's new", exact: true });
const prompt = (page: Page) => page.getByRole("button", { name: `New in ${RELEASE}` });
const lastSeen = (settings: { document: Record<string, unknown> }) =>
  (settings.document.general as Record<string, unknown> | undefined)?.lastSeenVersion;

test("opens highlights from the rail and records the release", async ({ page }) => {
  await mockLiveHeatmapApi(page);
  const settings = await mockSettingsApi(page, { general: { walkthroughSeen: true } });
  await page.goto("/");

  await railButton(page).click();
  await expect(flyout(page)).toHaveAccessibleName(`What's new in Qimchi ${RELEASE}`);
  await expect(flyout(page).getByRole("listitem")).not.toHaveCount(0);
  await expect.poll(() => lastSeen(settings)).toBe(RELEASE);

  await page.keyboard.press("Escape");
  await expect(flyout(page)).toBeHidden();

  await railButton(page).click();
  await page.mouse.click(700, 400);
  await expect(flyout(page)).toBeHidden();
});

test.describe("on launch", () => {
  // Override the automation flag so the launch prompt can appear.
  test.beforeEach(async ({ page }) => {
    await page.addInitScript(() =>
      Object.defineProperty(navigator, "webdriver", { get: () => false }),
    );
    await mockLiveHeatmapApi(page);
  });

  test("prompts after an update", async ({ page }) => {
    await mockSettingsApi(page, { general: { walkthroughSeen: true, lastSeenVersion: "0.0.1" } });
    await page.goto("/");

    await prompt(page).click();
    await expect(flyout(page)).toBeVisible();
    await expect(prompt(page)).toHaveCount(0);
  });

  test("does not prompt after the release was seen", async ({ page }) => {
    await mockSettingsApi(page, {
      general: { walkthroughSeen: true, lastSeenVersion: RELEASE },
    });
    await page.goto("/");

    await expect(railButton(page)).toBeVisible();
    await page.waitForTimeout(1000);
    await expect(prompt(page)).toHaveCount(0);
  });

  test("does not interrupt the first-launch walkthrough", async ({ page }) => {
    const settings = await mockSettingsApi(page);
    await page.goto("/");

    await expect(page.locator(".driver-popover-title")).toHaveText("Welcome to Qimchi");
    await expect(prompt(page)).toHaveCount(0);
    await expect.poll(() => lastSeen(settings)).toBe(RELEASE);
  });
});
