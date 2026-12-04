import type { PlotAppearanceSettings } from "../components/types";
import { DATE_FORMATS, type DateFormat } from "../utils/measurementDate";
import {
  FACTORY_APPEARANCE_SETTINGS,
  mergeAppearanceDefaults,
} from "../components/Plots/appearanceDefaults";

export type ThemePreference = "system" | "light" | "dark";
export type PlotWidthPercent = 33 | 50 | 66 | 100;
export type ExplorerSort = "name" | "timestamp" | "size" | "chrono";
export type ExplorerTimeZone = "utc" | "local";
export type ExportFormat = "png" | "svg";
export type ExportVariant = "light" | "dark";
/** Which plots adding a measurement creates. */
export type PlottingBehaviour = "heatmapOrLine" | "both" | "none";
export type LineCutDirection = "horizontal" | "vertical" | "oblique";

export const PLOT_WIDTHS: PlotWidthPercent[] = [33, 50, 66, 100];
/** Live refresh interval in milliseconds, from 100 to 1000 in steps of 50. */
export const LIVE_REFRESH_MIN_MS = 100;
export const LIVE_REFRESH_MAX_MS = 1000;
export const LIVE_REFRESH_STEP_MS = 50;
export const LIVE_REFRESH_STEPS = Array.from(
  { length: (LIVE_REFRESH_MAX_MS - LIVE_REFRESH_MIN_MS) / LIVE_REFRESH_STEP_MS + 1 },
  (_, i) => LIVE_REFRESH_MIN_MS + i * LIVE_REFRESH_STEP_MS,
);
/** Saved order and visibility for one plot type's filter list. */
export interface FilterListSettings {
  order: string[];
  hidden: string[];
}

export const ZOOM_STEPS = [0.5, 0.67, 0.75, 0.8, 0.9, 1, 1.1, 1.25, 1.5, 1.75, 2] as const;

export interface UserSettings {
  general: {
    theme: ThemePreference;
    zoom: number;
    plotWidth: PlotWidthPercent;
    /** Whether the first-launch walkthrough has been offered. */
    walkthroughSeen: boolean;
    /** Last release whose highlights the user opened, such as "0.7.3". */
    lastSeenVersion: string;
  };
  plots: {
    plottingBehaviour: PlottingBehaviour;
    squarify: boolean;
    /** Whether new measurements also recreate custom plots. */
    recreateCustomPlots: boolean;
    /** Initial LineCut direction. */
    lineCutDirection: LineCutDirection;
    /** Number of data steps a LineCut marker moves with Shift+arrow. */
    lineCutMarkerStep: number;
    /** Maximum number of closed plots retained for reopening. */
    closedPlotsLimit: number;
    /** Whether the color histogram's bars use a log scale. */
    colorHistogramLogCounts: boolean;
    /** Whether each plot shows when its measurement started. */
    showDate: boolean;
    /** Date format used by plots and Basket details. */
    dateFormat: DateFormat;
    /** Whether plot dates include seconds. */
    dateSeconds: boolean;
  };
  explorer: {
    sortBy: ExplorerSort;
    /** Time zone of the dates and times shown in the Explorer. */
    timeZone: ExplorerTimeZone;
    /** Whether Explorer times include seconds. */
    showSeconds: boolean;
  };
  live: {
    autoAddToBasket: boolean;
    /** Minimum supported live refresh interval in milliseconds. */
    minRefreshMs: number;
  };
  export: {
    formats: ExportFormat[];
    variants: ExportVariant[];
    // null keeps the exporter's built-in resolution.
    scale: number | null;
    // null saves desktop exports to ~/Downloads.
    folder: string | null;
  };
  desktop: {
    checkForUpdates: boolean;
    previewReleases: boolean;
  };
  developer: {
    /** Include timings.json in export archives. */
    exportTimings: boolean;
  };
  filters: {
    heatmap: FilterListSettings;
    line: FilterListSettings;
  };
  appearance: {
    heatmap: PlotAppearanceSettings;
    line: PlotAppearanceSettings;
  };
}

/** Closed-plot history limits and the threshold for the Settings warning. */
export const CLOSED_PLOTS_LIMIT = { min: 1, max: 100, recommended: 25 } as const;

/** Shift+arrow step sizes offered in Settings. */
export const LINE_CUT_MARKER_STEPS = [2, 3, 5, 10, 20] as const;

export const FACTORY_SETTINGS: UserSettings = {
  general: {
    theme: "system",
    zoom: 1,
    plotWidth: 50,
    walkthroughSeen: false,
    lastSeenVersion: "",
  },
  plots: {
    plottingBehaviour: "heatmapOrLine",
    squarify: false,
    recreateCustomPlots: true,
    lineCutDirection: "horizontal",
    lineCutMarkerStep: 5,
    closedPlotsLimit: 25,
    colorHistogramLogCounts: true,
    showDate: true,
    dateFormat: "DD-MM-YYYY HH:mm:ss",
    dateSeconds: true,
  },
  explorer: { sortBy: "timestamp", timeZone: "utc", showSeconds: false },
  live: { autoAddToBasket: true, minRefreshMs: 300 },
  export: { formats: ["png", "svg"], variants: ["light", "dark"], scale: null, folder: null },
  desktop: { checkForUpdates: true, previewReleases: false },
  developer: { exportTimings: false },
  filters: { heatmap: { order: [], hidden: [] }, line: { order: [], hidden: [] } },
  appearance: { heatmap: FACTORY_APPEARANCE_SETTINGS, line: FACTORY_APPEARANCE_SETTINGS },
};

type Json = Record<string, unknown>;

const isObject = (value: unknown): value is Json =>
  value !== null && typeof value === "object" && !Array.isArray(value);

// Leaves that are null by default accept a value of this type instead.
const NULLABLE_LEAF_TYPES: Record<string, string> = {
  "export.scale": "number",
  "export.folder": "string",
};

const ENUM_LEAVES: Record<string, readonly unknown[]> = {
  "general.theme": ["system", "light", "dark"],
  "general.plotWidth": PLOT_WIDTHS,
  "explorer.sortBy": ["name", "timestamp", "size", "chrono"],
  "explorer.timeZone": ["utc", "local"],
  "plots.plottingBehaviour": ["heatmapOrLine", "both", "none"],
  "plots.lineCutDirection": ["horizontal", "vertical", "oblique"],
  "plots.lineCutMarkerStep": LINE_CUT_MARKER_STEPS,
  "plots.dateFormat": DATE_FORMATS,
  "live.minRefreshMs": LIVE_REFRESH_STEPS,
};

// Filter-key lists accept strings only.
const STRING_LIST_LEAVES = new Set([
  "filters.heatmap.order",
  "filters.heatmap.hidden",
  "filters.line.order",
  "filters.line.hidden",
]);

// Allowed ranges for integer settings.
const INTEGER_LEAVES: Record<string, readonly [number, number]> = {
  "plots.closedPlotsLimit": [CLOSED_PLOTS_LIMIT.min, CLOSED_PLOTS_LIMIT.max],
};

/** The effective settings: stored values over the defaults, ignoring anything malformed. */
export const resolveSettings = (stored: unknown): UserSettings => {
  const resolve = (def: unknown, value: unknown, path: string): unknown => {
    if (path === "appearance.heatmap" || path === "appearance.line") {
      return mergeAppearanceDefaults(def as PlotAppearanceSettings, value);
    }
    if (isObject(def)) {
      const out: Json = {};
      for (const key of Object.keys(def)) {
        const childPath = path ? `${path}.${key}` : key;
        out[key] = resolve(def[key], isObject(value) ? value[key] : undefined, childPath);
      }
      return out;
    }
    if (value === undefined) return def;
    if (ENUM_LEAVES[path]) return ENUM_LEAVES[path].includes(value) ? value : def;
    if (INTEGER_LEAVES[path]) {
      const [min, max] = INTEGER_LEAVES[path];
      return Number.isInteger(value) && (value as number) >= min && (value as number) <= max
        ? value
        : def;
    }
    if (def === null) {
      return value === null || typeof value === NULLABLE_LEAF_TYPES[path] ? value : def;
    }
    if (Array.isArray(def)) {
      if (!Array.isArray(value) || value.length === 0) return def;
      if (STRING_LIST_LEAVES.has(path)) {
        const strings = value.filter((item): item is string => typeof item === "string");
        return strings.length > 0 ? [...new Set(strings)] : def;
      }
      return value;
    }
    return typeof value === typeof def ? value : def;
  };
  return resolve(FACTORY_SETTINGS, stored, "") as UserSettings;
};

const sameValue = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);

const factoryValueAt = (path: string[]): unknown =>
  path.reduce<unknown>((node, key) => (isObject(node) ? node[key] : undefined), FACTORY_SETTINGS);

/** Set a path, using null to remove values that match the factory default. */
export const patchFor = (path: string[], value: unknown): Json => {
  const leaves = (node: unknown, def: unknown): unknown => {
    if (isObject(node) && isObject(def)) {
      const out: Json = {};
      for (const key of Object.keys(node)) out[key] = leaves(node[key], def[key]);
      return out;
    }
    return sameValue(node, def) ? null : node;
  };
  let patch: unknown = leaves(value, factoryValueAt(path));
  for (let i = path.length - 1; i >= 0; i--) patch = { [path[i]]: patch };
  return patch as Json;
};

/** Validate settings and retain only values that differ from defaults. */
export const normalizeStored = (document: unknown): Json =>
  applyPatch({}, patchFor([], resolveSettings(document)));

/** Apply a patch to a stored document the way the backend does (null removes). */
export const applyPatch = (stored: Json, patch: Json): Json => {
  const out: Json = { ...stored };
  for (const [key, value] of Object.entries(patch)) {
    if (value === null) {
      delete out[key];
    } else if (isObject(value)) {
      const nested = applyPatch(isObject(out[key]) ? (out[key] as Json) : {}, value);
      if (Object.keys(nested).length) out[key] = nested;
      else delete out[key];
    } else {
      out[key] = value;
    }
  }
  return out;
};

export const resolveTheme = (preference: ThemePreference): "light" | "dark" => {
  if (preference !== "system") return preference;
  return typeof window !== "undefined" &&
    window.matchMedia?.("(prefers-color-scheme: dark)").matches
    ? "dark"
    : "light";
};

export const appearanceDefaultsFor = (
  settings: UserSettings,
  plotType: string,
): PlotAppearanceSettings =>
  plotType === "heatmap" ? settings.appearance.heatmap : settings.appearance.line;
