/** Date formats offered in Settings > Plots. */
export const DATE_FORMATS = [
  "DD-MM-YYYY HH:mm:ss",
  "YYYY-MM-DD HH:mm:ss",
  "DD/MM/YYYY HH:mm:ss",
  "MM/DD/YYYY HH:mm:ss",
  "D MMM YYYY, HH:mm",
  "DD-MM-YYYY",
] as const;

export type DateFormat = (typeof DATE_FORMATS)[number];

/** Attributes holding when a measurement started or ended. */
export const DATE_ATTRIBUTES = ["Timestamp", "run_timestamp", "completed_timestamp"];

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

interface Parts {
  year: number;
  month: number;
  day: number;
  hour: number;
  minute: number;
  second: number;
}

// Preserve the time written by the measurement instead of converting time zones.
const WRITTEN = /^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2}))?)?/;

const partsOf = (value: unknown): Parts | null => {
  if (typeof value === "string") {
    const match = WRITTEN.exec(value.trim());
    if (match) {
      const [, year, month, day, hour = "0", minute = "0", second = "0"] = match;
      return {
        year: Number(year),
        month: Number(month),
        day: Number(day),
        hour: Number(hour),
        minute: Number(minute),
        second: Number(second),
      };
    }
    if (!/^\d+(\.\d+)?$/.test(value.trim())) return null;
    value = Number(value);
  }
  if (typeof value !== "number" || !Number.isFinite(value)) return null;
  // Seconds since 1970, as QCoDeS stores them.
  const date = new Date(value * 1000);
  return {
    year: date.getFullYear(),
    month: date.getMonth() + 1,
    day: date.getDate(),
    hour: date.getHours(),
    minute: date.getMinutes(),
    second: date.getSeconds(),
  };
};

const pad = (n: number) => String(n).padStart(2, "0");

/** Format a measurement time, or return null for an invalid date. */
export const formatMeasurementDate = (
  value: unknown,
  format: DateFormat,
  { seconds = true }: { seconds?: boolean } = {},
): string | null => {
  const p = partsOf(value);
  if (!p) return null;
  return (seconds ? format : format.replace(":ss", ""))
    .replace("YYYY", String(p.year))
    .replace("MMM", MONTHS[p.month - 1] ?? pad(p.month))
    .replace("MM", pad(p.month))
    .replace("DD", pad(p.day))
    .replace(/\bD\b/, String(p.day))
    .replace("HH", pad(p.hour))
    .replace("mm", pad(p.minute))
    .replace("ss", pad(p.second));
};

/** Return the measurement start time from its loaded attributes. */
export const measurementStart = (attributes: Record<string, unknown> | undefined): unknown => {
  if (!attributes) return undefined;
  for (const key of ["Timestamp", "run_timestamp"]) {
    const value = attributes[key];
    if (value !== undefined && value !== null && value !== "" && value !== "N/A") return value;
  }
  return undefined;
};
