/** Axis ticks and titles in engineering units. */

import { niceTicks, SI_PREFIXES } from "../../utils/engineeringFormat";

export interface EngineeringUnitMeta {
  unit?: string;
  engineering_scale?: number;
  engineering_titles?: Record<string, string>;
}

/** A fixed major-tick step, in data units, and starting point of the step count. */
export interface TickSpacing {
  step?: number | null;
  start?: number | null;
}

// More fixed ticks than this would be unreadable, so automatic ticks are used instead.
const MAX_FIXED_TICKS = 200;
const MAX_MINOR_DIVISIONS = 20;

export interface EngineeringPresentation {
  /** The axis title for the chosen prefix, or undefined to leave it alone. */
  title?: string;
  tickvals: number[];
  ticktext: string[];
}

const formatTick = (value: number, step: number): string => {
  if (Math.abs(value) < Math.abs(step) * 1e-10) return "0";
  const decimals = Math.max(0, Math.min(8, -Math.floor(Math.log10(Math.abs(step))) + 1));
  return Number(value.toFixed(decimals)).toString().replace("-", "−");
};

/** Put a power of ten in front of the unit in a TeX axis title. */
const withPowerOfTen = (title: string, exponent: number): string => {
  if (!exponent) return title;
  const power = `10^{${exponent}}\\,`;
  return title.includes("\\left(")
    ? title.replace("\\left(", `\\left(${power}`)
    : title.replace(/\$$/, `\\;\\left(\\times 10^{${exponent}}\\right)$`);
};

/** Build ticks and a title for an axis range, or null without unit metadata. */
export const engineeringPresentation = (
  definition: EngineeringUnitMeta | undefined,
  values: number[],
  requestedTicks: number,
  spacing?: TickSpacing,
): EngineeringPresentation | null => {
  const titles = definition?.engineering_titles || {};
  const exponents = Object.keys(titles).map(Number).filter(Number.isFinite);
  // Put engineering prefixes on ticks when there is no unit title.
  const dimensionless = !exponents.length && definition?.unit === "";
  if (!values.length || (!exponents.length && !dimensionless)) return null;

  const unitScale = Number(definition?.engineering_scale ?? 1);
  if (!Number.isFinite(unitScale) || unitScale <= 0) return null;
  let minimum = Infinity;
  let maximum = -Infinity;
  for (const value of values) {
    if (value < minimum) minimum = value;
    if (value > maximum) maximum = value;
  }
  if (!Number.isFinite(minimum) || !Number.isFinite(maximum)) return null;
  const maxMagnitude = Math.max(Math.abs(minimum), Math.abs(maximum)) * unitScale;
  let desiredExponent = 0;
  if (maxMagnitude > 0 && Number.isFinite(maxMagnitude)) {
    desiredExponent = 3 * Math.floor(Math.log10(maxMagnitude) / 3);
  }
  // A unit that cannot take a prefix, e.g., V^2.s would read as (mV)^2.s. This shows the power of ten
  // in its title instead, so tiny or huge values do not all read as 0.
  const powerInTitle = !dimensionless && exponents.length === 1 && exponents[0] === 0;
  const exponent =
    dimensionless || powerInTitle
      ? Math.max(-24, Math.min(24, desiredExponent))
      : exponents.reduce((best, candidate) =>
          Math.abs(candidate - desiredExponent) < Math.abs(best - desiredExponent)
            ? candidate
            : best,
        );
  const displayFactor = unitScale / 10 ** exponent;
  const fixed = fixedTicks(
    minimum * displayFactor,
    maximum * displayFactor,
    spacing,
    displayFactor,
  );
  const { ticks: displayTicks, step } =
    fixed ?? niceTicks(minimum * displayFactor, maximum * displayFactor, requestedTicks);
  const tickPrefix = dimensionless ? SI_PREFIXES[exponent] || "" : "";
  return {
    title: dimensionless
      ? undefined
      : powerInTitle
        ? withPowerOfTen(titles["0"], exponent)
        : titles[String(exponent)],
    tickvals: displayTicks.map((tick) => tick / displayFactor),
    ticktext: displayTicks.map((tick) => {
      const text = formatTick(tick, step);
      // A bare "0m" reads as a unit, not a magnitude.
      return tickPrefix && text !== "0" ? `${text}${tickPrefix}` : text;
    }),
  };
};

/** Minor ticks dividing each major step, kept inside the data's extent. */
export const minorTickValues = (
  majors: number[],
  extent: number[],
  divisions: number,
): number[] => {
  if (majors.length < 2 || divisions < 2) return [];
  const majorStep = majors[1] - majors[0];
  const step = majorStep / divisions;
  const low = Math.min(...extent);
  const high = Math.max(...extent);
  const start = majors[0] - majorStep;
  const count = (majors.length + 1) * divisions;
  const ticks: number[] = [];
  for (let i = 1; i < count; i++) {
    if (i % divisions === 0) continue;
    const value = start + i * step;
    if (value >= low && value <= high) ticks.push(value);
  }
  return ticks;
};

/** Minor divisions per major step, as stored by Appearance on an axis. */
export const minorDivisions = (
  axis: { nticks?: unknown; minor?: { nticks?: unknown } } | undefined,
) => {
  const divisions = Math.round(
    Number(axis?.minor?.nticks ?? 5) / Math.max(1, Number(axis?.nticks ?? 5)),
  );
  return Number.isFinite(divisions) ? Math.min(MAX_MINOR_DIVISIONS, Math.max(1, divisions)) : 1;
};

/** Ticks at a fixed step inside [low, high], or null when there is no usable step. */
const fixedTicks = (
  low: number,
  high: number,
  spacing: TickSpacing | undefined,
  factor: number,
): { ticks: number[]; step: number } | null => {
  const step = Number(spacing?.step) * factor;
  if (!(step > 0) || !Number.isFinite(step)) return null;
  const origin = Number(spacing?.start ?? 0) * factor;
  const first = Math.ceil((low - origin) / step - 1e-9);
  const last = Math.floor((high - origin) / step + 1e-9);
  if (last < first || last - first + 1 > MAX_FIXED_TICKS) return null;
  const ticks: number[] = [];
  for (let i = first; i <= last; i++) ticks.push(origin + i * step);
  return { ticks, step };
};

/** The unit metadata the backend attaches to a figure, by axis. */
export const unitMetaFromLayout = (
  layout: unknown,
): Record<string, EngineeringUnitMeta | undefined> => {
  const meta = (layout as { meta?: { qimchi_units?: Record<string, EngineeringUnitMeta> } })?.meta;
  return meta?.qimchi_units ?? {};
};
