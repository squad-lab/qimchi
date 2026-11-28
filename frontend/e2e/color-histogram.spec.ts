import type { Page } from "@playwright/test";

import { expect, test } from "./coverage";
import liveHeatmap from "./fixtures/live-heatmap.json" with { type: "json" };
import { mockLiveHeatmapApi, openLiveHeatmap } from "./liveHeatmap";

// The color range is stored as percentages of the data range the backend sends.
const { cmin: DATA_MIN, cmax: DATA_MAX } = liveHeatmap.early.layout.coloraxis as {
  cmin: number;
  cmax: number;
};

/** The drawn color range as fractions of the data range, to two places. */
const drawnRange = (page: Page) =>
  page
    .evaluate(() => {
      const gd = (Array.from(document.querySelectorAll(".js-plotly-plot")) as any[]).find(
        (plot) => plot.data?.[0]?.type === "heatmap",
      );
      return [gd._fullLayout.coloraxis.cmin, gd._fullLayout.coloraxis.cmax] as number[];
    })
    .then((ends) =>
      ends.map((end) => Math.round(((end - DATA_MIN) / (DATA_MAX - DATA_MIN)) * 100) / 100),
    );

async function openHistogram(page: Page) {
  // Room for the whole plot card, so the handles can be dragged.
  await page.setViewportSize({ width: 1600, height: 900 });
  await mockLiveHeatmapApi(page);
  await openLiveHeatmap(page);
  await page.getByRole("button", { name: "Color Histogram" }).first().click();
  const panel = page.getByRole("group", { name: "Color range histogram" });
  await expect(panel).toBeVisible();
  return panel;
}

test("the color histogram sets the heat map's color range", async ({ page }) => {
  const panel = await openHistogram(page);
  await expect.poll(() => drawnRange(page)).toEqual([0, 1]);

  const upper = panel.getByRole("slider", { name: "Upper end of the color range" });
  await upper.focus();
  await upper.press("PageDown");
  await expect(upper).toHaveAttribute("aria-valuenow", "90");
  await expect.poll(() => drawnRange(page)).toEqual([0, 0.9]);

  // Drag the lower handle a quarter of the way up.
  const lower = panel.getByRole("slider", { name: "Lower end of the color range" });
  const handle = (await lower.boundingBox())!;
  const axis = (await upper.locator("..").boundingBox())!;
  const x = handle.x + handle.width / 2;
  const y = handle.y + handle.height / 2;
  await page.mouse.move(x, y);
  await page.mouse.down();
  await page.mouse.move(x, y - axis.height / 4, { steps: 5 });
  await page.mouse.up();
  await expect.poll(async () => (await drawnRange(page))[0]).toBeCloseTo(0.25, 1);
  await expect(lower).toHaveAttribute("aria-valuenow", /^2[4-6]/);

  await panel.getByRole("button", { name: "Show the whole range" }).click();
  await expect.poll(() => drawnRange(page)).toEqual([0, 1]);

  await page.keyboard.press("z");
  await expect(panel).toBeHidden();
  await page.keyboard.press("z");
  await expect(panel).toBeVisible();
});

test("an end can be typed as a value in the data's units", async ({ page }) => {
  const panel = await openHistogram(page);

  await panel.getByTitle("Upper end: click to type a value").click();
  const input = panel.getByRole("textbox", { name: "Type the upper end of the color range" });
  const shown = Number((await input.inputValue()).replace("−", "-"));
  // Type the middle of the range, in the same units as shown.
  await input.fill(String((shown * (DATA_MIN + DATA_MAX)) / 2 / DATA_MAX));
  await input.press("Enter");

  await expect.poll(async () => (await drawnRange(page))[1]).toBeCloseTo(0.5, 1);
});

test("a locked color range keeps its values while live data changes", async ({ page }) => {
  await page.setViewportSize({ width: 1600, height: 900 });
  const state = await mockLiveHeatmapApi(page);
  await openLiveHeatmap(page);
  await page.getByRole("button", { name: "Color histogram" }).first().click();
  const panel = page.getByRole("group", { name: "Color range histogram" });
  const drawn = () =>
    page.evaluate(() => {
      const gd = (Array.from(document.querySelectorAll(".js-plotly-plot")) as any[]).find(
        (plot) => plot.data?.[0]?.type === "heatmap",
      );
      return [gd._fullLayout.coloraxis.cmin, gd._fullLayout.coloraxis.cmax] as number[];
    });

  await panel.getByRole("slider", { name: "Upper end of the color range" }).press("PageDown");
  const upper = DATA_MIN + 0.9 * (DATA_MAX - DATA_MIN);
  await expect.poll(async () => (await drawn())[1] / upper).toBeCloseTo(1, 3);

  const lock = panel.getByRole("button", { name: "Lock color range values" });
  await lock.click();
  await expect(lock).toHaveAttribute("aria-pressed", "true");

  // The later frame's data runs from 1.5e-10 to 5.1e-10, so the locked upper
  // end moves down the widened histogram.
  state.frame = "later";
  const upperHandle = panel.getByRole("slider", { name: "Upper end of the color range" });
  await expect
    .poll(async () => Number(await upperHandle.getAttribute("aria-valuenow")), { timeout: 8_000 })
    .toBeLessThan(50);
  const [lockedLow, lockedHigh] = await drawn();
  expect(lockedLow / DATA_MIN).toBeCloseTo(1, 3);
  expect(lockedHigh / upper).toBeCloseTo(1, 3);

  // Unlocking keeps the upper end, which the new data reaches, and clips the lower one.
  await lock.click();
  await expect(lock).toHaveAttribute("aria-pressed", "false");
  await expect.poll(async () => (await drawn())[0] / 1.5e-10).toBeCloseTo(1, 3);
  expect((await drawn())[1] / upper).toBeCloseTo(1, 3);
});
