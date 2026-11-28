import { readFileSync } from "node:fs";

import type { Page } from "@playwright/test";

import { expect, test } from "./coverage";
import { mockLiveHeatmapApi } from "./liveHeatmap";
import { mockSettingsApi } from "./settingsMock";

test.describe.configure({ timeout: 60_000 });

const panel = (page: Page) => page.locator('[data-tour="appearance-panel"]');

/** Open both live plots and show Appearance for the requested type. */
async function openAppearance(page: Page, type: "heatmap" | "line") {
  await mockLiveHeatmapApi(page);
  await mockSettingsApi(page, { plots: { plottingBehaviour: "both" } });
  await page.setViewportSize({ width: 1600, height: 1000 });
  await page.goto("/");
  await page.getByRole("button", { name: "Live Measurements" }).click();
  await page.getByText("live-heat", { exact: true }).dblclick();
  await expect(page.locator(".js-plotly-plot")).toHaveCount(2, { timeout: 15_000 });
  const card = page
    .locator("[data-plot-id]")
    .filter({ has: page.locator(type === "heatmap" ? ".hm" : ".scatterlayer .trace") })
    .first();
  await card.getByRole("button", { name: "Edit appearance" }).dispatchEvent("click");
  await expect(panel(page)).toBeVisible();
}

/** Read the first rendered trace and axes for the requested plot type. */
const drawn = (page: Page, type: "heatmap" | "scatter") =>
  page.evaluate((type) => {
    const gd = (Array.from(document.querySelectorAll(".js-plotly-plot")) as any[]).find(
      (plot) => plot.data?.[0]?.type === type,
    );
    const trace = gd._fullData[0];
    const axis = (name: string) => {
      const a = gd._fullLayout[name];
      return {
        tickwidth: a.tickwidth,
        ticklen: a.ticklen,
        tickangle: a.tickangle,
        asked: gd.layout[name].tickangle,
        type: a.type,
      };
    };
    return {
      line: trace.line && {
        color: trace.line.color,
        width: trace.line.width,
        dash: trace.line.dash,
      },
      marker: trace.marker && { size: trace.marker.size, symbol: trace.marker.symbol },
      mode: trace.mode,
      x: axis("xaxis"),
      y: axis("yaxis"),
      cmin: gd._fullLayout.coloraxis?.cmin,
      cmax: gd._fullLayout.coloraxis?.cmax,
    };
  }, type);

const line = (page: Page) => drawn(page, "scatter");

test("line and marker settings reach the line plot", async ({ page }) => {
  await openAppearance(page, "line");
  const style = panel(page);

  await style.getByLabel("Select color #ee854a").click();
  await expect.poll(async () => (await line(page)).line.color).toBe("#ee854a");

  await style.getByLabel("Line width").fill("6");
  await expect.poll(async () => (await line(page)).line.width).toBe(6);

  await style.getByLabel("Line dash style").click();
  await page
    .getByRole("listbox", { name: "Line dash style" })
    .getByRole("option")
    .filter({ has: page.getByText("Dash", { exact: true }) })
    .click();
  await expect.poll(async () => (await line(page)).line.dash).toBe("dash");

  await style.getByLabel("Marker size").fill("10");
  await expect.poll(async () => (await line(page)).marker.size).toBe(10);

  await style.getByLabel("Line mode").click();
  await page
    .getByRole("listbox", { name: "Line mode" })
    .getByRole("option")
    .filter({ has: page.getByText("Lines", { exact: true }) })
    .click();
  await expect.poll(async () => (await line(page)).mode).toBe("lines");
});

test("tick width, length and angle reach the axis", async ({ page }) => {
  await openAppearance(page, "line");
  await panel(page).getByRole("button", { name: "Y-Axis", exact: true }).click();

  await panel(page).getByLabel("Y-axis major tick width").fill("4");
  await panel(page).getByLabel("Y-axis major tick length").fill("10");
  await panel(page).getByLabel("Y-axis major tick angle").fill("45");

  await expect
    .poll(async () => (await line(page)).y)
    .toMatchObject({ tickwidth: 4, ticklen: 10, tickangle: 45 });
});

test("Reset to defaults restores the plot's appearance", async ({ page }) => {
  await openAppearance(page, "line");
  await panel(page).getByLabel("Select color #d65f5f").click();
  await panel(page).getByRole("button", { name: "X-Axis", exact: true }).click();
  await panel(page).getByLabel("X-axis major tick length").fill("12");
  await expect.poll(async () => (await line(page)).line.color).toBe("#d65f5f");

  await panel(page).getByRole("button", { name: "Reset to defaults" }).click();

  await expect.poll(async () => (await line(page)).line.color).toBe("#6acc64");
  expect((await line(page)).x.ticklen).toBe(6);
});

test("a theme exported from one plot can be imported back", async ({ page }, testInfo) => {
  await openAppearance(page, "line");
  await panel(page).getByLabel("Select color #956cb4").click();
  await panel(page).getByLabel("Line width").fill("5");
  await expect.poll(async () => (await line(page)).line.color).toBe("#956cb4");

  const download = page.waitForEvent("download");
  await panel(page).getByRole("button", { name: "Export theme" }).click();
  const file = testInfo.outputPath("theme.json");
  await (await download).saveAs(file);
  const theme = JSON.parse(readFileSync(file, "utf-8"));
  expect(theme.plotType).toBeTruthy();
  expect(theme.settings.line).toMatchObject({ color: "#956cb4", width: 5 });

  await panel(page).getByRole("button", { name: "Reset to defaults" }).click();
  await expect.poll(async () => (await line(page)).line.color).toBe("#6acc64");

  await panel(page)
    .getByLabel("Import theme file")
    .setInputFiles({
      name: "theme.json",
      mimeType: "application/json",
      buffer: Buffer.from(JSON.stringify(theme)),
    });
  await expect
    .poll(async () => (await line(page)).line)
    .toMatchObject({
      color: "#956cb4",
      width: 5,
    });
});

test("the color range narrows the heat map colors and reset restores them", async ({ page }) => {
  await openAppearance(page, "heatmap");
  const full = await drawn(page, "heatmap");

  const sliders = panel(page).locator('input[type="range"]');
  await sliders.first().fill("20");
  await sliders.last().fill("80");
  await expect.poll(async () => (await drawn(page, "heatmap")).cmin).toBeGreaterThan(full.cmin);
  expect((await drawn(page, "heatmap")).cmax).toBeLessThan(full.cmax);

  await panel(page).getByRole("button", { name: "Reset color range" }).click();
  const near = (a: number, b: number) => Math.abs(a - b) <= Math.abs(b) * 1e-6;
  await expect.poll(async () => near((await drawn(page, "heatmap")).cmin, full.cmin)).toBe(true);
  expect(near((await drawn(page, "heatmap")).cmax, full.cmax)).toBe(true);
});

test("Color Range warns that it will be removed", async ({ page }) => {
  await openAppearance(page, "heatmap");

  await panel(page).getByLabel("Color Range will be removed").hover();
  await expect(
    page.getByRole("tooltip", { name: /will be removed in a future version/ }),
  ).toBeVisible();
});
