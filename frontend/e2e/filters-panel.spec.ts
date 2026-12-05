import type { Locator, Page } from "@playwright/test";

import { expect, test } from "./coverage";
import { mockLiveHeatmapApi } from "./liveHeatmap";
import { mockSettingsApi } from "./settingsMock";
import { FILTER_LABELS } from "../src/utils/filterNames";

// Opening two live plots can take longer when several tests run in parallel.
test.describe.configure({ timeout: 60_000 });

type MockState = Awaited<ReturnType<typeof mockLiveHeatmapApi>>;

const panel = (page: Page) => page.locator('[data-tour="filters-panel"]');

/** Open both live plots and show Filters for the requested type. */
async function openFilters(
  page: Page,
  type: "heatmap" | "line",
  settings: Record<string, unknown> = {},
): Promise<MockState> {
  const state = await mockLiveHeatmapApi(page);
  await mockSettingsApi(page, { plots: { plottingBehaviour: "both" }, ...settings });
  await page.setViewportSize({ width: 1600, height: 1000 });
  await page.goto("/");
  await page.getByRole("button", { name: "Live Measurements" }).click();
  await page.getByText("live-heat", { exact: true }).dblclick();
  await expect(page.locator(".js-plotly-plot")).toHaveCount(2, { timeout: 15_000 });
  const card = page
    .locator("[data-plot-id]")
    .filter({ has: page.locator(type === "heatmap" ? ".hm" : ".scatterlayer .trace") })
    .first();
  await card.getByRole("button", { name: "Edit filters" }).dispatchEvent("click");
  await expect(panel(page)).toBeVisible();
  return state;
}

async function apply(page: Page, state: MockState) {
  const before = state.transformRequests.length;
  await panel(page).getByText("Apply", { exact: true }).click();
  await expect.poll(() => state.transformRequests.length).toBeGreaterThan(before);
  return state.transformRequests.at(-1)!;
}

// Exclude the Applied and Saved Presets tabs from the filter list.
async function filterTabs(page: Page): Promise<Locator[]> {
  const tabs = await panel(page).getByRole("tab").all();
  const filters: Locator[] = [];
  for (const tab of tabs) {
    const name = (await tab.textContent())?.trim();
    if (name !== "Applied" && name !== "Saved Presets") filters.push(tab);
  }
  return filters;
}

for (const type of ["heatmap", "line"] as const) {
  test(`each filter offered for a ${type} sends its own filter key`, async ({ page }) => {
    test.setTimeout(150_000);
    const state = await openFilters(page, type);
    const tabs = await filterTabs(page);
    expect(tabs.length).toBeGreaterThan(type === "heatmap" ? 20 : 10);
    const names = await panel(page).getByRole("tab").allTextContents();
    expect(names).toContain(type === "heatmap" ? "Rotate Heatmap" : "Polynomial Fit");
    expect(names).not.toContain(type === "heatmap" ? "Polynomial Fit" : "Rotate Heatmap");

    for (const tab of tabs) {
      const label = (await tab.textContent())!.trim();
      await tab.click();
      const sent = await apply(page, state);
      const key = sent.filters_order.at(-1) as string;
      // The R_in tab writes its subscript as markup, so only its tail is text.
      const expected = FILTER_LABELS[key];
      expect(expected, `${label} sent ${key}`).toBeDefined();
      expect(expected.endsWith(label), `${label} sent ${key}`).toBe(true);
      expect(sent.filters_opts[key]).toBeDefined();
    }
  });
}

test("the image filters send the options chosen in their tabs", async ({ page }) => {
  const state = await openFilters(page, "heatmap");
  const choose = (group: string, option: string) =>
    panel(page)
      .getByRole("radiogroup", { name: group })
      .getByRole("radio", { name: option })
      .click();

  await panel(page).getByRole("tab", { name: "Butterworth" }).click();
  await choose("Butterworth filter type", "Fast changes");
  await choose("Butterworth filter direction", "Both");
  let sent = await apply(page, state);
  expect(sent.filters_opts.butterworth).toMatchObject({ kind: "highpass", axis: "both" });

  await panel(page).getByRole("tab", { name: "FFT" }).click();
  await choose("FFT direction", "Both");
  await choose("FFT window", "None");
  sent = await apply(page, state);
  expect(sent.filters_opts.fft).toMatchObject({ axis: "both", window: "none" });

  await panel(page).getByRole("tab", { name: "Sobel Edges" }).click();
  await choose("Sobel direction", "Along Y");
  sent = await apply(page, state);
  expect(sent.filters_opts.sobel).toMatchObject({ direction: "y" });

  await panel(page).getByRole("tab", { name: "Find Lines" }).click();
  await choose("Number of lines to find", "3");
  sent = await apply(page, state);
  expect(sent.filters_opts.radon).toMatchObject({ show: "lines", lines: 3 });
  await choose("Radon result", "Radon");
  await expect
    .poll(() => state.transformRequests.at(-1)!.filters_opts.radon?.show)
    .toBe("sinogram");

  await panel(page).getByRole("tab", { name: "Line Direction" }).click();
  await choose("Structure tensor result", "Line strength");
  sent = await apply(page, state);
  expect(sent.filters_opts.structure_tensor).toMatchObject({ show: "coherence" });

  expect(state.transformRequests.at(-1)!.filters_order).toEqual([
    "butterworth",
    "fft",
    "sobel",
    "radon",
    "structure_tensor",
  ]);
});

test("a filter that replaces the axes disables LineCut for its plot", async ({ page }) => {
  const state = await openFilters(page, "heatmap");
  const heatmap = state.transformResult as { layout: { meta?: Record<string, unknown> } };
  state.transformResult = {
    ...heatmap,
    layout: { ...heatmap.layout, meta: { ...heatmap.layout.meta, qimchi_new_axes: true } },
  };

  await panel(page).getByRole("tab", { name: "FFT" }).click();
  await apply(page, state);
  await page.keyboard.press("Escape");

  await page.getByRole("button", { name: "LineCut Tool" }).first().dispatchEvent("click");
  await expect(page.getByText(/LineCut is not available on an FFT/).first()).toBeVisible();
  expect(await page.locator(".js-plotly-plot").count()).toBe(2);
});

test("Settings hides filters and the panel reports how many are hidden", async ({ page }) => {
  await openFilters(page, "line");
  await panel(page).getByRole("button", { name: "Hide or reorder filters in Settings" }).click();

  const settings = page.getByRole("region", { name: "LinePlot filters" });
  await expect(settings).toBeVisible();
  await settings.getByRole("switch", { name: "Show FFT" }).click();
  await settings.getByRole("switch", { name: "Show Butterworth" }).click();
  await expect(settings.getByRole("switch", { name: "Show FFT" })).toHaveAttribute(
    "aria-checked",
    "false",
  );
  await page.keyboard.press("Escape");

  const names = await panel(page).getByRole("tab").allTextContents();
  expect(names).not.toContain("FFT");
  expect(names).not.toContain("Butterworth");
  await panel(page)
    .getByRole("button", { name: /2 filters are hidden/ })
    .click();
  await expect(settings.getByRole("switch", { name: "Show FFT" })).toBeVisible();
  await settings.getByRole("switch", { name: "Show FFT" }).click();
  await page.keyboard.press("Escape");
  await expect(panel(page).getByRole("tab", { name: "FFT" })).toBeVisible();
  await expect(panel(page).getByRole("button", { name: /1 filter is hidden/ })).toBeVisible();
});

test("the Filters panel lists filters in the order chosen in Settings", async ({ page }) => {
  await openFilters(page, "line", { filters: { line: { order: ["fft", "normalize"] } } });
  const filterNames = async () =>
    (await panel(page).getByRole("tab").allTextContents())
      .map((name) => name.trim())
      .filter((name) => !["Applied", "Saved Presets", "Sliders"].includes(name));

  expect((await filterNames()).slice(0, 3)).toEqual(["FFT", "Normalize", "Differentiate"]);

  await panel(page).getByRole("button", { name: "Hide or reorder filters in Settings" }).click();
  await page.getByRole("button", { name: "Move Differentiate up" }).click();
  await page.keyboard.press("Escape");
  await expect
    .poll(async () => (await filterNames()).slice(0, 3))
    .toEqual(["FFT", "Differentiate", "Normalize"]);
});

test("a hidden filter stays listed on a plot that uses it", async ({ page }) => {
  const state = await openFilters(page, "line", { filters: { line: { hidden: ["sma"] } } });
  await expect(panel(page).getByRole("tab", { name: "Moving Average" })).toHaveCount(0);
  await expect(panel(page).getByRole("button", { name: /1 filter is hidden/ })).toBeVisible();

  await panel(page)
    .getByRole("button", { name: /1 filter is hidden/ })
    .click();
  await page.getByRole("switch", { name: "Show Moving Average" }).click();
  await page.keyboard.press("Escape");
  await panel(page).getByRole("tab", { name: "Moving Average" }).click();
  await apply(page, state);
  await panel(page).getByRole("button", { name: "Hide or reorder filters in Settings" }).click();
  await page.getByRole("switch", { name: "Show Moving Average" }).click();
  await page.keyboard.press("Escape");

  await expect(panel(page).getByRole("tab", { name: "Moving Average" })).toBeVisible();
  await expect(
    panel(page).getByLabel("Hidden in Settings, listed because this plot uses it"),
  ).toBeVisible();
});
