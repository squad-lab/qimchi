import { afterEach, describe, expect, it, vi } from "vitest";

import {
  clampRange,
  clipOutliers,
  fromPercent,
  heatmapHistogram,
  heatmapValueRange,
  histogramSpan,
  isFullRange,
  previewDelayMs,
  shiftRange,
  toPercent,
  unlockedRange,
  valueAtFraction,
} from "./colorHistogram";

const heatmap = (z: unknown, layout = {}) => ({ data: [{ type: "heatmap", z }], layout });

describe("heat map value range", () => {
  it("prefers the color axis, as the plot does", () => {
    expect(heatmapValueRange(heatmap([[1, 2]], { coloraxis: { cmin: -5, cmax: 5 } }))).toEqual([
      -5, 5,
    ]);
  });

  it("falls back to the data, skipping empty points", () => {
    expect(
      heatmapValueRange(
        heatmap([
          [3, NaN, -2],
          [7, null, 1],
        ]),
      ),
    ).toEqual([-2, 7]);
  });

  it("reads Plotly's binary arrays", () => {
    const bytes = new Uint8Array(new Float64Array([1, 4, 2, 8]).buffer);
    const bdata = btoa(String.fromCharCode(...bytes));
    expect(heatmapValueRange(heatmap({ dtype: "f8", bdata, shape: [2, 2] }))).toEqual([1, 8]);
  });

  it("has none for a map without values", () => {
    expect(heatmapValueRange(heatmap([[NaN, NaN]]))).toBeNull();
    expect(heatmapValueRange({ data: [{ type: "scatter" }] })).toBeNull();
  });
});

describe("heat map histogram", () => {
  it("counts every value into a bin, the largest into the last", () => {
    const histogram = heatmapHistogram(heatmap([[0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10]]), 10)!;
    expect(histogram.total).toBe(11);
    expect(Array.from(histogram.counts)).toEqual([1, 1, 1, 1, 1, 1, 1, 1, 1, 2]);
  });

  it("puts values outside a stale color axis into the end bins", () => {
    const histogram = heatmapHistogram(
      heatmap([[-1, 0.5, 2]], { coloraxis: { cmin: 0, cmax: 1 } }),
      2,
    )!;
    expect(Array.from(histogram.counts)).toEqual([1, 2]);
  });

  it("keeps a map whose points are all equal in one bin", () => {
    const histogram = heatmapHistogram(heatmap([[3, 3, 3]]), 4)!;
    expect(histogram.counts[0]).toBe(3);
  });
});

describe("percent ranges", () => {
  const histogram = heatmapHistogram(heatmap([Array.from({ length: 1000 }, (_, i) => i)]), 100)!;

  it("converts between values and percentages of the data range", () => {
    expect(toPercent(histogram, 499.5)).toBeCloseTo(50);
    expect(fromPercent(histogram, 25)).toBeCloseTo(249.75);
  });

  it("finds values at a fraction of the points", () => {
    expect(valueAtFraction(histogram, 0.5)).toBeCloseTo(499.5, 0);
    expect(valueAtFraction(histogram, 0)).toBe(0);
    expect(valueAtFraction(histogram, 1)).toBeCloseTo(999);
  });

  it("clips the outermost points", () => {
    const [low, high] = clipOutliers(histogram, 0.01);
    expect(low).toBeCloseTo(1, 0);
    expect(high).toBeCloseTo(99, 0);
  });

  it("keeps the ends inside the data and apart", () => {
    expect(clampRange([-5, 120], "low")).toEqual([0, 100]);
    expect(clampRange([60, 40], "low")).toEqual([60, 60.1]);
    expect(clampRange([60, 40], "high")).toEqual([39.9, 40]);
  });

  it("moves both ends together without passing the data's ends", () => {
    expect(shiftRange([20, 60], 10)).toEqual([30, 70]);
    expect(shiftRange([20, 60], 60)).toEqual([60, 100]);
    expect(shiftRange([20, 60], -50)).toEqual([0, 40]);
  });

  it("treats no range and the whole range alike", () => {
    expect(isFullRange(null)).toBe(true);
    expect(isFullRange([0, 100])).toBe(true);
    expect(isFullRange([0, 90])).toBe(false);
  });
});

describe("locked ranges", () => {
  it("widens the histogram to show locked values outside the data", () => {
    expect(histogramSpan([0, 10], null)).toEqual([0, 10]);
    expect(histogramSpan([0, 10], [-5, 4])).toEqual([-5, 10]);
    expect(histogramSpan([0, 10], [2, 4])).toEqual([0, 10]);
  });

  it("unlocks to the same values where the data reaches them", () => {
    expect(unlockedRange([0, 10], [2, 8])).toEqual([20, 80]);
    expect(unlockedRange([0, 10], [-5, 20])).toBeNull();
    expect(unlockedRange([0, 10], [5, 20])).toEqual([50, 100]);
    expect(unlockedRange([3, 3], [0, 1])).toBeNull();
  });
});

describe("decoding a binary heat map", () => {
  afterEach(() => vi.restoreAllMocks());

  const binary = () => {
    const bytes = new Uint8Array(new Float64Array([1, 4, NaN, 8, 2, 6]).buffer);
    return { dtype: "f8", bdata: btoa(String.fromCharCode(...bytes)), shape: [2, 3] };
  };

  it("happens once for its range and its histogram", () => {
    const decode = vi.spyOn(globalThis, "atob");
    const plot = heatmap(binary());

    const range = heatmapValueRange(plot);
    const histogram = heatmapHistogram(plot, 7);

    expect(decode).toHaveBeenCalledTimes(1);
    expect(range).toEqual([1, 8]);
    expect(histogram?.total).toBe(5);
    expect(Array.from(histogram?.counts ?? [])).toEqual([1, 1, 0, 1, 0, 1, 1]);
  });

  it("keeps the rows on the array as Plotly does", () => {
    const z = binary() as ReturnType<typeof binary> & { _inputArray?: Float64Array[] };

    heatmapHistogram(heatmap(z), 4, [0, 8]);

    expect(z._inputArray?.map((row) => Array.from(row))).toEqual([
      [1, 4, NaN],
      [8, 2, 6],
    ]);
  });
});

describe("previews while dragging", () => {
  it("follow every frame on ordinary heat maps", () => {
    expect(previewDelayMs(0)).toBe(0);
    expect(previewDelayMs(150_000)).toBe(0);
  });

  it("wait longer on larger heat maps, up to a limit", () => {
    expect(previewDelayMs(1_000_000)).toBe(100);
    expect(previewDelayMs(2_500_000)).toBe(250);
    expect(previewDelayMs(50_000_000)).toBe(300);
  });
});
