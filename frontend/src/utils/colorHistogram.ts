import { forEachNumeric2D, keepDecodedRows } from "./numericArrays";

/** A color range stored as percentages of the data range. */
export type PercentRange = [number, number];

export interface ValueHistogram {
  min: number;
  max: number;
  counts: Uint32Array;
  total: number;
}

type HeatmapLike = {
  data?: Array<{ type?: string; z?: unknown; zmin?: unknown; zmax?: unknown }>;
  layout?: { coloraxis?: { cmin?: unknown; cmax?: unknown } };
};

export const HISTOGRAM_BINS = 100;
/** The smallest gap between the two ends, in percent. */
export const MIN_RANGE_GAP = 0.1;
export const FULL_RANGE: PercentRange = [0, 100];

const finite = (value: unknown): value is number =>
  typeof value === "number" && Number.isFinite(value);

const heatmapTraces = (plot: HeatmapLike) =>
  (plot.data ?? []).filter((trace) => trace.type === "heatmap");

/**
 * Return the values represented by the color-range percentages.
 * Prefer the color axis, then trace limits, then the data itself.
 */
export const heatmapValueRange = (plot: HeatmapLike): [number, number] | null => {
  const axis = plot.layout?.coloraxis;
  if (finite(axis?.cmin) && finite(axis?.cmax)) return [axis.cmin, axis.cmax];

  let min = Infinity;
  let max = -Infinity;
  for (const trace of heatmapTraces(plot)) {
    if (finite(trace.zmin) && finite(trace.zmax)) {
      min = Math.min(min, trace.zmin);
      max = Math.max(max, trace.zmax);
    } else {
      keepDecodedRows(trace.z);
      forEachNumeric2D(trace.z, (value) => {
        if (value < min) min = value;
        if (value > max) max = value;
      });
    }
  }
  return min <= max ? [min, max] : null;
};

/** Count a heat map's values into equal bins spanning its value range, or `span`. */
export const heatmapHistogram = (
  plot: HeatmapLike,
  bins = HISTOGRAM_BINS,
  span?: [number, number],
): ValueHistogram | null => {
  const range = span ?? heatmapValueRange(plot);
  if (!range) return null;
  const [min, max] = range;
  const counts = new Uint32Array(bins);
  const scale = max > min ? bins / (max - min) : 0;
  let total = 0;
  for (const trace of heatmapTraces(plot)) {
    keepDecodedRows(trace.z);
    forEachNumeric2D(trace.z, (value) => {
      if (!Number.isFinite(value)) return;
      const bin = Math.floor((value - min) * scale);
      counts[bin < 0 ? 0 : bin >= bins ? bins - 1 : bin]++;
      total++;
    });
  }
  return total ? { min, max, counts, total } : null;
};

/** The value below which a fraction of the points lie, interpolated within its bin. */
export const valueAtFraction = (histogram: ValueHistogram, fraction: number): number => {
  const { min, max, counts, total } = histogram;
  const target = Math.min(1, Math.max(0, fraction)) * total;
  const width = (max - min) / counts.length;
  let seen = 0;
  for (let bin = 0; bin < counts.length; bin++) {
    const count = counts[bin];
    if (count > 0 && seen + count >= target) {
      return min + (bin + (target - seen) / count) * width;
    }
    seen += count;
  }
  return max;
};

export const toPercent = (histogram: ValueHistogram, value: number): number =>
  histogram.max > histogram.min
    ? ((value - histogram.min) / (histogram.max - histogram.min)) * 100
    : 0;

export const fromPercent = (histogram: ValueHistogram, percent: number): number =>
  histogram.min + ((histogram.max - histogram.min) * percent) / 100;

/** Keep both ends within the data range and separated by the minimum gap. */
export const clampRange = ([low, high]: PercentRange, moved: "low" | "high"): PercentRange => {
  const clamp = (value: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, value));
  if (moved === "low") {
    const nextLow = clamp(low, 0, 100 - MIN_RANGE_GAP);
    return [nextLow, clamp(high, nextLow + MIN_RANGE_GAP, 100)];
  }
  const nextHigh = clamp(high, MIN_RANGE_GAP, 100);
  return [clamp(low, 0, nextHigh - MIN_RANGE_GAP), nextHigh];
};

/** Move both ends together, stopping at the ends of the data. */
export const shiftRange = ([low, high]: PercentRange, by: number): PercentRange => {
  const shift = Math.min(100 - high, Math.max(-low, by));
  return [low + shift, high + shift];
};

/** The range holding all but `tail` of the points at each end. */
export const clipOutliers = (histogram: ValueHistogram, tail = 0.01): PercentRange =>
  clampRange(
    [
      toPercent(histogram, valueAtFraction(histogram, tail)),
      toPercent(histogram, valueAtFraction(histogram, 1 - tail)),
    ],
    "high",
  );

/** The span a histogram covers: the data, widened to show values locked outside it. */
export const histogramSpan = (
  data: [number, number],
  locked: [number, number] | null | undefined,
): [number, number] =>
  locked ? [Math.min(data[0], locked[0]), Math.max(data[1], locked[1])] : data;

/** Convert locked values to percentages when unlocking the range. */
export const unlockedRange = (
  data: [number, number],
  locked: [number, number],
): PercentRange | null => {
  if (!(data[1] > data[0])) return null;
  const percent = (value: number) => ((value - data[0]) / (data[1] - data[0])) * 100;
  const range = clampRange(
    [Math.max(0, percent(locked[0])), Math.min(100, percent(locked[1]))],
    "high",
  );
  return isFullRange(range) ? null : range;
};

/** Return whether a stored range covers the complete data range. */
export const isFullRange = (range: PercentRange | null | undefined): boolean =>
  !range || (range[0] <= 0 && range[1] >= 100);

/**
 * Return the delay between previews while dragging a handle.
 * Large heat maps are throttled because each preview redraws the plot.
 */
export const previewDelayMs = (points: number): number => {
  const delay = Math.min(300, Math.round(points / 10_000));
  return delay > 16 ? delay : 0;
};
