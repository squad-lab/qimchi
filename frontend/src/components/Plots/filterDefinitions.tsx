import type React from "react";
import {
  AudioLines,
  ChartColumn,
  ChartGantt,
  ChartLine,
  ChartSpline,
  Contrast,
  createLucideIcon,
  Crosshair,
  FlipHorizontal,
  Frame,
  Gauge,
  Rotate3D,
  Ruler,
  ScanBarcode,
  Sliders,
  SlidersHorizontal,
  Zap,
  type LucideIcon,
} from "lucide-react";

import { FILTER_LABELS } from "../../utils/filterNames";
import TexMath from "../TexMath";
import { LogChartIcon } from "./UtilComponents";

// Not in lucide-react 0.x; paths from lucide 1.83.
const Angle = createLucideIcon("angle", [
  ["path", { d: "M3 3v16a2 2 0 0 0 2 2h16", key: "angle-1" }],
  ["path", { d: "M3 11a10 10 0 0 1 10 10", key: "angle-2" }],
]);
const StrokeLineJoinRound = createLucideIcon("stroke-line-join-round", [
  ["path", { d: "M11 21v-2.002", key: "join-1" }],
  ["path", { d: "M3 3h8a10 10 0 0110 10v8", key: "join-2" }],
  ["path", { d: "M5 13H3", key: "join-3" }],
  ["path", { d: "M9 13h1a1 1 0 011 1v1", key: "join-4" }],
]);

export interface FilterDefinition {
  name: string;
  icon: LucideIcon | React.ComponentType<{ size?: number; className?: string }>;
  description: string;
}

/** The filters each plot type offers, in their built-in order. */
export const FILTER_CATEGORIES: Record<"1d" | "2d", string[]> = {
  "1d": [
    "diff",
    "savgol",
    "sma",
    "normalize",
    "log_scale",
    "transform",
    "polyfit",
    "bg_corr_constant",
    "bg_corr_linear",
    "butterworth",
    "fft",
  ],
  "2d": [
    "flip",
    "diff_x",
    "diff_y",
    "savgol",
    "normalize",
    "gamma_corr",
    "log_corr",
    "sig_corr",
    "rescale_intensity",
    "bg_corr_constant",
    "bg_corr_row_mean",
    "bg_corr_col_mean",
    "bg_corr_plane",
    "log_scale",
    "transform",
    "r_in_correction",
    "rotate",
    "butterworth",
    "fft",
    "sobel",
    "radon",
    "structure_tensor",
  ],
};

// Definitions shared by the Filters panel and Settings.
export const FILTER_DEFINITIONS: Record<string, FilterDefinition> = {
  diff: {
    name: FILTER_LABELS.diff,
    icon: ChartGantt,
    description: "Differentiate the data",
  },
  diff_y: {
    name: FILTER_LABELS.diff_y,
    icon: ChartColumn,
    description: "Differentiate along X-axis",
  },
  diff_x: {
    name: FILTER_LABELS.diff_x,
    icon: ChartGantt,
    description: "Differentiate along Y-axis",
  },
  log_scale: {
    name: FILTER_LABELS.log_scale,
    icon: LogChartIcon,
    description: "Apply log scale to an axis",
  },
  savgol: {
    name: FILTER_LABELS.savgol,
    icon: ChartSpline,
    description: "Smooth data with a Savitzky-Golay filter",
  },
  sma: {
    name: FILTER_LABELS.sma,
    icon: ChartSpline,
    description: "Smooth data with a simple moving average",
  },
  normalize: {
    name: FILTER_LABELS.normalize,
    icon: SlidersHorizontal,
    description: "Divide by the largest magnitude or standardize to z-scores",
  },
  polyfit: {
    name: FILTER_LABELS.polyfit,
    icon: ChartLine,
    description: "Fit a polynomial to the line plot",
  },
  transform: {
    name: FILTER_LABELS.transform,
    icon: Ruler,
    description: "Scale or invert Y/Z values",
  },
  r_in_correction: {
    name: FILTER_LABELS.r_in_correction,
    icon: Zap,
    description: "Correct bias for the voltage drop across an inline resistance",
  },
  rotate: {
    name: FILTER_LABELS.rotate,
    icon: Rotate3D,
    description: "Rotate a HeatMap by an angle set with the mouse or arrow keys",
  },
  butterworth: {
    name: FILTER_LABELS.butterworth,
    icon: StrokeLineJoinRound,
    description:
      "Smooths the data or keeps only its fast changes. The cutoff is relative to the highest frequency allowed by the sample spacing: one cycle every two points. At the cutoff, a sine's amplitude is halved. Filtering runs forward and backward to not shift the features.",
  },
  fft: {
    name: FILTER_LABELS.fft,
    icon: AudioLines,
    description:
      "Shows the amplitude at each frequency in the data's unit. Frequency is measured in cycles per unit of the swept axis, such as 1/V for a gate sweep. Uneven sweeps are resampled onto a regular grid. LineCut is unavailable because the axes represent frequency rather than measurement coordinates.",
  },
  sobel: {
    name: FILTER_LABELS.sobel,
    icon: Frame,
    description:
      "Highlights edges, such as transition lines, as the change per grid step. Averaging across neighboring rows or columns makes edges clearer than a simple derivative.",
  },
  radon: {
    name: FILTER_LABELS.radon,
    icon: ScanBarcode,
    description:
      "Finds the strongest straight lines with the Radon transform and reports their slopes in the axis units. It detects thin lines rather than steps, so apply Sobel Edges or a derivative first for raw-current maps. In the Radon view, distances use grid steps and LineCut is unavailable.",
  },
  structure_tensor: {
    name: FILTER_LABELS.structure_tensor,
    icon: Angle,
    description:
      "Shows the local line direction and reports the dominant slope in the axis units. When X and Y use compatible units, angles follow the data coordinates; otherwise they follow a square plot. Points without a clear direction remain blank.",
  },
  flip: {
    name: FILTER_LABELS.flip,
    icon: FlipHorizontal,
    description: "Invert the color scale by multiplying Z values by -1",
  },
  gamma_corr: {
    name: FILTER_LABELS.gamma_corr,
    icon: Contrast,
    description: "Adjust contrast with gamma correction",
  },
  log_corr: {
    name: FILTER_LABELS.log_corr,
    icon: LogChartIcon,
    description: "Apply logarithmic correction",
  },
  sig_corr: {
    name: FILTER_LABELS.sig_corr,
    icon: Gauge,
    description: "Adjust dynamic range with a sigmoid correction",
  },
  rescale_intensity: {
    name: FILTER_LABELS.rescale_intensity,
    icon: Sliders,
    description: "Rescale intensity values to full range",
  },
  bg_corr_constant: {
    name: FILTER_LABELS.bg_corr_constant,
    icon: Crosshair,
    description: "Subtract a constant offset baseline",
  },
  bg_corr_linear: {
    name: FILTER_LABELS.bg_corr_linear,
    icon: Crosshair,
    description: "Subtract a linear baseline",
  },
  bg_corr_row_mean: {
    name: FILTER_LABELS.bg_corr_row_mean,
    icon: Crosshair,
    description: "Subtract the mean of a selected row",
  },
  bg_corr_col_mean: {
    name: FILTER_LABELS.bg_corr_col_mean,
    icon: Crosshair,
    description: "Subtract the mean of a selected column",
  },
  bg_corr_plane: {
    name: FILTER_LABELS.bg_corr_plane,
    icon: Crosshair,
    description: "Subtract a plane defined by 3 points",
  },
};

// Typeset the R_in label; other labels are plain text.
export const filterTitle = (key: string): React.ReactNode =>
  key === "r_in_correction" ? (
    <>
      <TexMath tex="R_\mathrm{in}" fallback="R_in" /> Correction
    </>
  ) : (
    (FILTER_DEFINITIONS[key]?.name ?? key)
  );

/** The filters a plot type offers, in their built-in order. */
export const filtersFor = (type: "heatmap" | "line"): string[] =>
  Object.keys(FILTER_DEFINITIONS).filter((key) =>
    FILTER_CATEGORIES[type === "heatmap" ? "2d" : "1d"].includes(key),
  );
