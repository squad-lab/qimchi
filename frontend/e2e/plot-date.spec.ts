import type { Page } from "@playwright/test";

import { expect, test } from "./coverage";
import { mockLiveHeatmapApi } from "./liveHeatmap";
import { mockSettingsApi } from "./settingsMock";

test.describe.configure({ timeout: 60_000 });

async function openPlot(page: Page, plots: Record<string, unknown> = {}) {
  await mockLiveHeatmapApi(page);
  await mockSettingsApi(page, { plots });
  await page.goto("/");
  await page.getByRole("button", { name: "Live Measurements" }).click();
  await page.getByText("live-heat", { exact: true }).dblclick();
  await expect(page.locator(".js-plotly-plot")).toHaveCount(1, { timeout: 15_000 });
}

test("plot shows the measurement start time", async ({ page }) => {
  await openPlot(page);

  await expect(page.locator(".plot-date-badge")).toHaveText("16-09-2026 09:00:05");
});

test("plot date uses the format selected in Settings", async ({ page }) => {
  await openPlot(page, { dateFormat: "YYYY-MM-DD HH:mm:ss" });

  await expect(page.locator(".plot-date-badge")).toHaveText("2026-09-16 09:00:05");
});

test("plot date can be hidden in Settings", async ({ page }) => {
  await openPlot(page, { showDate: false });

  await expect(page.locator(".plot-date-badge")).toHaveCount(0);
});
