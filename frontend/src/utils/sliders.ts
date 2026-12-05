import type { SliderConfig, SliderReduction } from "../components/interfaces";
import { engineeringFormatter } from "./engineeringFormat";

export const SLIDER_REDUCTIONS: readonly SliderReduction[] = ["mean", "std"];

export const isSliderReduction = (value: unknown): value is SliderReduction =>
  SLIDER_REDUCTIONS.includes(value as SliderReduction);

/** Set how a slider uses its dimension; `undefined` picks one value. */
export const withSliderMode = (
  config: SliderConfig,
  mode: SliderReduction | undefined,
): SliderConfig => {
  const next = { ...config };
  if (mode) next.mode = mode;
  else delete next.mode;
  return next;
};

/** Return whether two slider states would draw different data. */
export const sliderChanged = (a?: SliderConfig, b?: SliderConfig): boolean =>
  a?.value !== b?.value || a?.mode !== b?.mode;

/**
 * Format a slider value as its label, or use the SI prefix selected for the
 * slider's range, matching the plot axes.
 */
export const sliderText = (config: SliderConfig, value: number): string =>
  config.labels?.[Math.round(value)] ??
  engineeringFormatter(config.unit, [config.min, config.max])(value);

/** Merge backend slider definitions with valid values and modes from the current plot state. */
export const visibleSliders = (
  available: Record<string, SliderConfig>,
  current: Record<string, SliderConfig>,
): Record<string, SliderConfig> =>
  Object.fromEntries(
    Object.entries(available).map(([key, config]) => [
      key,
      withSliderMode(
        { ...config, value: current[key]?.value ?? config.min },
        current[key] ? current[key].mode : config.mode,
      ),
    ]),
  );

/**
 * How many steps a slider has.
 */
export const sliderSteps = (config: SliderConfig): number =>
  config.step > 0 && config.max > config.min
    ? Math.max(1, Math.round((config.max - config.min) / config.step))
    : 0;

/** The value at a step of the slider; the last step is exactly the maximum. */
export const sliderValueAt = (config: SliderConfig, index: number): number => {
  const steps = sliderSteps(config);
  if (steps === 0) return config.min;
  if (index >= steps) return config.max;
  return config.min + (Math.max(0, index) * (config.max - config.min)) / steps;
};

/** The step nearest to a value. */
export const sliderIndexOf = (config: SliderConfig, value: number): number => {
  const steps = sliderSteps(config);
  if (steps === 0) return 0;
  const index = Math.round(((value - config.min) / (config.max - config.min)) * steps);
  return Math.min(steps, Math.max(0, index));
};
