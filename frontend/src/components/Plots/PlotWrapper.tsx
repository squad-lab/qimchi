import React, {
  useState,
  useEffect,
  useId,
  useRef,
  useCallback,
  useMemo,
  startTransition,
} from "react";
import { flushSync } from "react-dom";
import axios from "axios";
import {
  Maximize2,
  Minimize2,
  Palette,
  X,
  Lock,
  Download,
  RotateCcw,
  Paintbrush,
  ImageDown,
  ImagePlus,
  ArrowLeftRight,
  PocketKnife,
  Scissors,
  ScanLine,
  ScissorsLineDashed,
  Pin,
  PinOff,
  RulerDimensionLine,
  GripVertical,
  ClipboardCopy,
  AlertTriangle,
  ChartBarBig,
} from "lucide-react";

import { Data, Layout, Config } from "plotly.js";
import type { AxisType, Dash } from "plotly.js";

// Local imports
import plotlyColorscales from "./plotly_colorscales_plotlyjs.json";
import { applyThemeToLayout, lightTheme } from "./themes";
import { PlotAPI, type TransformPlotRequest } from "../../services/plotAPI";
import { holdPlotContext } from "../../services/plotContexts";
import { PROD_BACKEND_URL } from "../../config";
import "./PlotWrapper.css";
import PlotComponent from "./Plot";
import LineCutGuide from "./LineCutGuide";
import LineCutPopup from "./LineCutPopup";
import ColorRangeHistogram from "./ColorRangeHistogram";
import type { ColorRange } from "./ColorRangeHistogram";
import { LineCutMarkerBar, LineCutMarkerOverlay } from "./LineCutMarkers";
import { useLineCutMarkers } from "./useLineCutMarkers";
import { useLineCutStore } from "../../stores/lineCutStore";
import { plotToPng, withDrawnSize } from "../../utils/plotImage";
import AppearanceModal from "./AppearanceModal";
import FiltersModal from "./FiltersModal";
import SlideOpen from "./SlideOpen";
import { usePlotPanelStore } from "../../stores/plotPanelStore";
import type { AppliedFilter } from "../../components/interfaces";
import type { PlotAppearanceSettings } from "../../components/types";
import type { AttrData, PlotConfiguration, SliderConfig } from "../../components/interfaces";
import { useToast } from "../../hooks/useToast";
import { usePlotStore } from "../../stores/plotStore";
import { useSettingsStore } from "../../stores/settingsStore";
import { useThemeStore } from "../../stores/themeStore";
import { appearanceDefaultsFor } from "../../settings/userSettings";
import {
  appearanceOverrides as diffAppearance,
  FACTORY_APPEARANCE_SETTINGS,
  mergeAppearanceDefaults,
} from "./appearanceDefaults";
import type { PlotPersistentState } from "../../components/interfaces";
import usePainterStore from "../../stores/painterStore";
import Tooltip from "../Tooltip";
import { useShortcut } from "../../hooks/useGlobalShortcuts";
import { useStableCallback } from "../../hooks/useStableCallback";
import { filterLabel } from "../../utils/filterNames";
import RibbonFlyout from "./RibbonFlyout";
import {
  exportPlotImages,
  registerPlotExport,
  type PlotExportPayload,
} from "../../services/exportAPI";
import { PLOT_WIDTHS, type LineCutDirection } from "../../settings/userSettings";
import { findFrontier, type Frontier } from "../../utils/liveFrontier";
import {
  numeric2DExtent,
  numericExtent,
  toNumeric2DArray,
  toNumericArray,
} from "../../utils/numericArrays";
import { engineeringPresentation, unitMetaFromLayout, minorTickValues } from "./engineeringTicks";
import { engineeringFormatter, type AxisUnitMeta } from "../../utils/engineeringFormat";
import { normalizeMixedLatexTitle } from "../../utils/latexTitle";
import { sliderChanged } from "../../utils/sliders";
import { formatMeasurementDate, measurementStart } from "../../utils/measurementDate";
import {
  cutPlotAxis,
  OBLIQUE_CUT_CAVEAT,
  sampleLineCut,
  unrotatePoint,
  type CutPoint,
  type RotationMeta,
} from "../../utils/lineCut";

type PlotlyJSON = {
  data: Data[];
  layout: Partial<Layout>;
  config?: Partial<Config>;
};

type PlotLiveStatus = "live" | "paused" | "error" | "completed";

type LineCutMode = "x" | "y" | "oblique";

/** Preset link to apply with the filters; null clears it. */
type PresetLink = { presetId: number | null };

// Horizontal cuts vary X and therefore use the fixed-Y mode.
const LINE_CUT_MODE_FOR_DIRECTION: Record<LineCutDirection, LineCutMode> = {
  horizontal: "y",
  vertical: "x",
  oblique: "oblique",
};

type QimchiAxesMeta = Partial<Record<"x" | "y" | "z", { variable?: string; dependent?: boolean }>>;

class SupersededTransformError extends Error {}

const COLORBAR_TITLE_ANNOTATION_NAME = "qimchi-colorbar-title";

// Match the backend's larger base size for leading MathJax fractions.
const COLORBAR_TITLE_FONT_SIZE = 16;
const COLORBAR_TITLE_MATH_FONT_SIZE = 20;

const colorbarTitleFontSize = (text: unknown): number =>
  typeof text === "string" && text.replace(/^\$+/, "").startsWith("\\frac")
    ? COLORBAR_TITLE_MATH_FONT_SIZE
    : COLORBAR_TITLE_FONT_SIZE;

const createColorbarTitleAnnotation = (text: string) => ({
  name: COLORBAR_TITLE_ANNOTATION_NAME,
  text,
  xref: "paper" as const,
  yref: "paper" as const,
  x: 1.02,
  xshift: 6.75,
  y: 0.84,
  yshift: -8,
  xanchor: "left" as const,
  yanchor: "bottom" as const,
  align: "left" as const,
  textangle: 0,
  showarrow: false,
  font: { size: colorbarTitleFontSize(text) },
});

type Props = {
  plotJson: PlotlyJSON;
  plotRef?: string;
  plotStatus?: PlotLiveStatus;
  onClose?: () => void;
  /** Shows a drag handle; arrow keys on it move the plot by one place. */
  onMoveBy?: (offset: number) => void;
  /** Toggle whether this plot stays on its measurement during Next/Prev. */
  onTogglePinned?: (pinned: boolean) => void;
  plotConfig?: PlotConfiguration;
  onUpdateConfig?: (config: Partial<PlotConfiguration>) => void;
  /** Called when a filter, slider, swap or reset starts changing the plot's config. */
  onTransformStart?: () => void;
  /** Called when such an operation ends without updating the config. */
  onTransformEnd?: () => void;
  onFiltersModalOpenChange?: (isOpen: boolean) => void;
  availableSliders?: Record<string, SliderConfig>; // Sliders from backend
  onAddPlot?: (config: Omit<PlotConfiguration, "id">) => void;
  onSwapAxesChange?: (swapped: boolean) => void;
  measurementInfo?: AttrData;
  widthPercent?: number;
};

// Helper function to get colorscale data from name
const getColorscaleData = (
  name: string,
): string | Array<[number, string]> | Array<Array<number | string>> => {
  const key = name.toLowerCase().replace(/_r$/, "");

  // First, try to get from our JSON file
  if (key in plotlyColorscales) {
    return plotlyColorscales[key as keyof typeof plotlyColorscales] as Array<[number, string]>;
  }

  // Fallback: return capitalized name for built-in Plotly colorscales
  const builtInMap: Record<string, string> = {
    viridis: "Viridis",
    plasma: "Plasma",
    inferno: "Inferno",
    magma: "Magma",
    cividis: "Cividis",
    blues: "Blues",
    greens: "Greens",
    greys: "Greys",
    oranges: "Oranges",
    purples: "Purples",
    reds: "Reds",
    ylorrd: "YlOrRd",
    ylorbr: "YlOrBr",
    ylgnbu: "YlGnBu",
    ylgn: "YlGn",
    spectral: "Spectral",
    rdylbu: "RdYlBu",
    rdylgn: "RdYlGn",
    rdbu: "RdBu",
    piyg: "PiYG",
    prgn: "PRGn",
    brbg: "BrBG",
    puor: "PuOr",
    rdgy: "RdGy",
    turbo: "Turbo",
    hot: "Hot",
    jet: "Jet",
    rainbow: "Rainbow",
    sinebow: "Sinebow",
  };
  return builtInMap[key] || key.charAt(0).toUpperCase() + key.slice(1);
};

// Retain line-compatible filters and map axis-specific differences to 1D diff.
const LINE_CUT_FILTERS = new Set([
  "diff",
  "savgol",
  "sma",
  "normalize",
  "log_scale",
  "transform",
  "polyfit",
  "bg_corr_constant",
  "bg_corr_linear",
]);

type AxisLevels = Pick<PlotAppearanceSettings, "x" | "y">;

// Linear axes get engineering ticks; log axes keep Plotly's decades, written as powers of ten.
const exponentLayout = (type: string) =>
  type === "log"
    ? { exponentformat: "power" as const, showexponent: "all" as const }
    : { exponentformat: "none" as const, showexponent: "none" as const };

/** Plotly's own fixed step, for linear axes the engineering ticks do not handle. */
const fixedSpacingLayout = (major: PlotAppearanceSettings["x"]["maj"]) =>
  major.dtick && major.dtick > 0 && major.type === "linear"
    ? { tickmode: "linear" as const, dtick: major.dtick, tick0: major.tick0 ?? 0 }
    : {};

/** A color picked by the user, or undefined, so the plot follows the light or dark theme. */
const pickedColor = <A extends "x" | "y", L extends "maj" | "min">(
  value: string,
  axis: A,
  level: L,
  key: "gridcolor" | "tickcolor",
): string | undefined =>
  value && value !== (FACTORY_APPEARANCE_SETTINGS as AxisLevels)[axis][level][key]
    ? value
    : undefined;

const lineCutFilters = (
  appliedFilters: AppliedFilter[],
): { filters_order: string[]; filters_opts: Record<string, unknown> } => {
  const filters_order: string[] = [];
  const filters_opts: Record<string, unknown> = {};
  appliedFilters.forEach((filter) => {
    const name = filter.name === "diff_x" || filter.name === "diff_y" ? "diff" : filter.name;
    if (LINE_CUT_FILTERS.has(name) && !filters_order.includes(name)) {
      filters_order.push(name);
      filters_opts[name] = filter.options ?? {};
    }
  });
  return { filters_order, filters_opts };
};

// Matplotlib-style "_r" names select the reversed map; Plotly reverses via reversescale.
const isReversedColorscale = (name: string): boolean => /_r$/i.test(name);

const PlotWrapper: React.FC<Props> = ({
  plotJson,
  plotRef,
  plotStatus = "completed",
  onClose,
  onMoveBy,
  onTogglePinned,
  plotConfig,
  onUpdateConfig,
  onTransformStart,
  onTransformEnd,
  onFiltersModalOpenChange,
  availableSliders = {},
  onAddPlot,
  onSwapAxesChange,
  measurementInfo,
  widthPercent,
}) => {
  const { showToast } = useToast();

  // Detect plot type from plotJson
  const detectPlotType = (plotData: PlotlyJSON): string => {
    if (!plotData.data || plotData.data.length === 0) {
      return "line";
    }

    const firstTrace = plotData.data[0];
    // Check for heatmap types
    if (firstTrace.type === "heatmap") {
      return "heatmap";
    }

    // Default to line plot for scatter, line, etc.
    return "line";
  };

  const plotType = detectPlotType(plotJson);
  const isHeatmapPlot = plotType === "heatmap";

  // Extract plot title from plotJson
  const getPlotTitle = (plotData: PlotlyJSON): string => {
    const layout = plotData.layout;
    if (!layout) return "";

    if (typeof layout.title === "string") {
      return layout.title;
    }

    if (layout.title && typeof layout.title === "object" && layout.title.text) {
      return layout.title.text;
    }

    return "";
  };

  const plotTitle = getPlotTitle(plotJson);
  const titleLayout = plotJson.layout?.title;
  const plotSubtitle = (typeof titleLayout === "object" && titleLayout?.subtitle?.text) || "";
  // Filters that depend on sweep order cannot use a measured x axis.
  const xAxisIsMeasured = Boolean(
    (
      (plotJson?.layout as { meta?: { qimchi_axes?: Record<string, { dependent?: boolean }> } })
        ?.meta?.qimchi_axes ?? {}
    ).x?.dependent,
  );

  const [isMaximized, setIsMaximized] = useState(false);
  // The Viewer has one Appearance and one Filters panel; each shows one plot at a time.
  const fallbackPanelId = useId();
  const panelPlotId = plotConfig?.id ?? fallbackPanelId;
  const isAppearanceModalOpen = usePlotPanelStore((state) => state.open.appearance === panelPlotId);
  const isFiltersModalOpen = usePlotPanelStore((state) => state.open.filters === panelPlotId);
  // Squarify state - when true, force the plot container to maintain 1:1 aspect ratio
  const isSquareMode = useSettingsStore((state) => state.settings.plots.squarify);
  const showDate = useSettingsStore((state) => state.settings.plots.showDate);
  const dateFormat = useSettingsStore((state) => state.settings.plots.dateFormat);
  const dateSeconds = useSettingsStore((state) => state.settings.plots.dateSeconds);
  // Keep the last measurement details so exports work after its Basket card is removed.
  const plotPath = plotConfig?.fpath;
  const lastMeasurementInfo = useRef<{ fpath?: string; info?: AttrData }>({});
  useEffect(() => {
    if (measurementInfo) lastMeasurementInfo.current = { fpath: plotPath, info: measurementInfo };
  }, [measurementInfo, plotPath]);
  const exportMeasurementInfo = () => {
    const last = lastMeasurementInfo.current;
    return measurementInfo ?? (last.fpath === plotPath ? last.info : undefined);
  };
  const interfaceZoom = useSettingsStore((state) => state.settings.general.zoom);
  // A plot stores only what differs from the user's defaults, so changing a
  // default in Settings reaches every plot that has not overridden that value.
  const appearanceDefaults = useSettingsStore((state) =>
    appearanceDefaultsFor(state.settings, plotType),
  );
  const [appearanceOverrideValues, setAppearanceOverrideValues] = useState<Record<string, unknown>>(
    {},
  );
  const appearanceSettings = useMemo(
    () => mergeAppearanceDefaults(appearanceDefaults, appearanceOverrideValues),
    [appearanceDefaults, appearanceOverrideValues],
  );
  const appearanceDefaultsRef = useRef(appearanceDefaults);
  appearanceDefaultsRef.current = appearanceDefaults;
  const setAppearanceSettings = useCallback((next: PlotAppearanceSettings) => {
    const overrides = diffAppearance(next, appearanceDefaultsRef.current);
    setAppearanceOverrideValues(overrides);
    return overrides;
  }, []);
  const [customizedPlotJson, setCustomizedPlotJson] = useState<PlotlyJSON>(plotJson);
  const exportPlotJson = useMemo<PlotlyJSON>(
    () => ({
      ...customizedPlotJson,
      // Apply on-screen typography before serializing the export.
      layout: applyThemeToLayout(customizedPlotJson.layout, lightTheme),
    }),
    [customizedPlotJson],
  );
  // Tracked apart so losing focus (a clicked button turning disabled while it
  // works) does not hide the ribbon from a pointer that is still on the plot.
  const [isHovered, setIsHovered] = useState(false);
  const [isFocusWithin, setIsFocusWithin] = useState(false);
  const isHoveredOrFocused = isHovered || isFocusWithin;
  const [relayoutData, setRelayoutData] = useState<Record<string, unknown> | null>(null);
  const [activePlotRef, setActivePlotRef] = useState<string | undefined>(plotRef);

  // Store the original plot JSON (never modified, always the raw data from backend)
  const [originalPlotJson, setOriginalPlotJson] = useState<PlotlyJSON>(plotJson);
  // Store the base plot JSON (original or filtered, before appearance modifications)
  const [basePlotJson, setBasePlotJson] = useState<PlotlyJSON>(plotJson);
  // Use the figure metadata because Next and Previous replace originalPlotJson
  // without changing the plotJson prop.
  const figureStart = (
    originalPlotJson.layout?.meta as { qimchi_measured_at?: unknown } | undefined
  )?.qimchi_measured_at;
  const measurementDate = showDate
    ? formatMeasurementDate(
        figureStart ?? measurementStart(measurementInfo as Record<string, unknown> | undefined),
        dateFormat,
        { seconds: dateSeconds },
      )
    : null;
  // Wait for the figure metadata before showing that its start time is unavailable.
  const dateBadge =
    showDate && (measurementDate || originalPlotJson.layout?.meta) ? (
      <div
        className="plot-date-badge absolute bottom-1 left-3 z-20 inline-flex items-center rounded-full border border-gray-200 bg-white/90 px-2 py-0.5 shadow-sm dark:bg-gray-800/90"
        role="note"
        aria-label={measurementDate ? `Measured ${measurementDate}` : undefined}
        title={measurementDate ? undefined : "No start time is available for this measurement."}
      >
        {measurementDate ? (
          <span className="text-xs font-medium tabular-nums text-gray-700 dark:text-gray-200">
            {measurementDate}
          </span>
        ) : (
          <span className="text-xs italic text-gray-400 dark:text-gray-500">
            Start time unavailable
          </span>
        )}
      </div>
    ) : null;

  useEffect(() => {
    setActivePlotRef(plotRef);
  }, [plotRef]);
  // Defer context release while this plot uses the reference.
  useEffect(() => (activePlotRef ? holdPlotContext(activePlotRef) : undefined), [activePlotRef]);

  const handleRelayout = useCallback((data: Record<string, unknown>) => {
    const nativeTitleKey = "coloraxis.colorbar.title.text";
    const axisTitleKey = Object.keys(data).find((key) => /^[xy]axis\.title\.text$/.test(key));
    const annotationTitleKey = Object.keys(data).find((key) =>
      /^annotations\[\d+\]\.text$/.test(key),
    );
    const titleKey = Object.prototype.hasOwnProperty.call(data, nativeTitleKey)
      ? nativeTitleKey
      : axisTitleKey || annotationTitleKey;
    const normalizedTitle = titleKey ? normalizeMixedLatexTitle(data[titleKey]) : undefined;
    const normalizedData =
      !titleKey || normalizedTitle === data[titleKey]
        ? data
        : { ...data, [titleKey]: normalizedTitle };
    setRelayoutData((current) => ({ ...(current || {}), ...normalizedData }));

    if (!titleKey || typeof normalizedTitle !== "string") return;
    const axisTitleMatch = titleKey.match(/^([xy])axis\.title\.text$/);
    if (axisTitleMatch) {
      const axis = axisTitleMatch[1] as "x" | "y";
      const retainEditedAxisTitle = (figure: PlotlyJSON): PlotlyJSON => {
        const layout = { ...(figure.layout as any) };
        const axisKey = `${axis}axis`;
        const axisLayout = { ...(layout[axisKey] || {}) };
        const title =
          typeof axisLayout.title === "object"
            ? { ...axisLayout.title }
            : { text: axisLayout.title || "" };
        title.text = normalizedTitle;
        axisLayout.title = title;
        layout[axisKey] = axisLayout;

        // A manual title is a display override. Retain engineering tick
        // scaling, but do not replace the edited title when its prefix changes.
        const meta = { ...(layout.meta || {}) };
        const unitDefinitions = { ...(meta.qimchi_units || {}) };
        const definition = { ...(unitDefinitions[axis] || {}) };
        const engineeringTitles = { ...(definition.engineering_titles || {}) };
        for (const exponent of Object.keys(engineeringTitles)) {
          engineeringTitles[exponent] = normalizedTitle;
        }
        definition.engineering_titles = engineeringTitles;
        unitDefinitions[axis] = definition;
        meta.qimchi_units = unitDefinitions;
        layout.meta = meta;
        return { ...figure, layout };
      };

      setBasePlotJson(retainEditedAxisTitle);
      setCustomizedPlotJson(retainEditedAxisTitle);
      return;
    }

    const annotationIndexMatch = titleKey.match(/^annotations\[(\d+)\]\.text$/);
    const annotationIndex = annotationIndexMatch ? Number(annotationIndexMatch[1]) : null;

    const retainEditedColorbarTitle = (figure: PlotlyJSON): PlotlyJSON => {
      const layout = { ...(figure.layout as any) };
      const annotations = Array.isArray(layout.annotations)
        ? layout.annotations.map((annotation: any) => ({ ...annotation }))
        : [];
      const targetIndex =
        annotationIndex === null
          ? annotations.findIndex(
              (annotation: any) => annotation?.name === COLORBAR_TITLE_ANNOTATION_NAME,
            )
          : annotationIndex;
      if (
        annotationIndex !== null &&
        annotations[targetIndex]?.name !== COLORBAR_TITLE_ANNOTATION_NAME
      ) {
        return figure;
      }
      if (targetIndex >= 0) {
        annotations[targetIndex].text = normalizedTitle;
      } else {
        annotations.push(createColorbarTitleAnnotation(normalizedTitle));
      }
      layout.annotations = annotations;

      const coloraxis = { ...(layout.coloraxis || {}) };
      const colorbar = { ...(coloraxis.colorbar || {}) };
      const title =
        typeof colorbar.title === "object" ? { ...colorbar.title } : { text: colorbar.title || "" };
      title.text = "";
      colorbar.title = title;
      coloraxis.colorbar = colorbar;
      layout.coloraxis = coloraxis;

      const meta = { ...(layout.meta || {}) };
      const unitDefinitions = { ...(meta.qimchi_units || {}) };
      const zDefinition = { ...(unitDefinitions.z || {}) };
      const engineeringTitles = { ...(zDefinition.engineering_titles || {}) };
      for (const exponent of Object.keys(engineeringTitles)) {
        engineeringTitles[exponent] = normalizedTitle;
      }
      zDefinition.engineering_titles = engineeringTitles;
      unitDefinitions.z = zDefinition;
      meta.qimchi_units = unitDefinitions;
      layout.meta = meta;
      return { ...figure, layout };
    };

    setBasePlotJson(retainEditedColorbarTitle);
    setCustomizedPlotJson(retainEditedColorbarTitle);
  }, []);

  // Capture the current plot state for backend export.
  const exportPayload = useStableCallback((): PlotExportPayload | null =>
    plotConfig && customizedPlotJson
      ? {
          plot_json: withDrawnSize(exportPlotJson, plotContainerRef.current),
          fpath: plotConfig.fpath,
          relayout_data: relayoutData,
          applied_filters: appliedFilters,
          measurement_info: exportMeasurementInfo(),
          title: plotTitle,
        }
      : null,
  );
  useEffect(() => {
    if (!plotConfig?.id) return;
    return registerPlotExport(plotConfig.id, exportPayload);
  }, [plotConfig?.id, exportPayload]);

  // Save plot as PNG & SVG
  const handleSavePlotImages = async () => {
    const payload = exportPayload();
    if (!payload) {
      showToast("No plot configuration or plot data available.", "error");
      return;
    }

    try {
      showToast("Starting export... This may take a moment.", "info");
      const outcome = await exportPlotImages(payload);
      showToast(
        outcome.savedTo ? `Saved to ${outcome.savedTo}` : `Downloaded ${outcome.filename}`,
        "success",
      );
    } catch (error: any) {
      console.error("Export error:", error);
      showToast(
        error.response?.data?.message || error.message || "Failed to export plot images",
        "error",
      );
    }
  };

  // Render the current Plotly view and copy it to the clipboard.
  const exportScale = useSettingsStore((state) => state.settings.export.scale);
  const handleCopyToClipboard = () => {
    const graph = plotContainerRef.current?.querySelector<HTMLElement>(".js-plotly-plot");
    if (!graph) {
      showToast("The plot is not drawn yet.", "warning");
      return;
    }
    if (!navigator.clipboard?.write || typeof ClipboardItem === "undefined") {
      showToast("This browser does not allow copying images to the clipboard.", "error");
      return;
    }
    const dark = useThemeStore.getState().theme === "dark";
    const image = plotToPng(graph, exportScale ?? 2, dark);
    // Start the clipboard write within the click's user-activation window.
    navigator.clipboard
      .write([new ClipboardItem({ "image/png": image })])
      .then(() => showToast("Copied the plot to the clipboard.", "success"))
      .catch((error: unknown) => {
        console.error("Clipboard copy failed:", error);
        showToast("Could not copy the plot to the clipboard.", "error");
      });
  };

  // Save light/dark PNGs and append markdown to notes
  const handleSendToNotes = async () => {
    if (!plotConfig || !customizedPlotJson) {
      showToast("No plot configuration or plot data available.", "error");
      return;
    }

    try {
      showToast("Starting export to notes... This may take a moment.", "info");

      const axiosResponse = await axios.post(
        `${PROD_BACKEND_URL}/export-plot-images/send-to-notes`,
        {
          plot_json: withDrawnSize(exportPlotJson, plotContainerRef.current),
          fpath: plotConfig.fpath,
          relayout_data: relayoutData,
          applied_filters: appliedFilters,
          measurement_info: exportMeasurementInfo(),
        },
        {
          headers: { "Content-Type": "application/json" },
          responseType: "json",
        },
      );

      const data = axiosResponse.data;
      if (axiosResponse.status >= 200 && data && data.success) {
        showToast(data.message || "Exported and saved to notes", "success");
        try {
          window.dispatchEvent(
            new CustomEvent("notes:open", {
              detail: {
                datasetPath: plotConfig.fpath,
                openPanel: true,
              },
            }),
          );

          // Force Notes panel to reload content even when the same target is already selected.
          window.dispatchEvent(
            new CustomEvent("notes:refresh", {
              detail: {
                datasetPath: plotConfig.fpath,
              },
            }),
          );
        } catch {
          // ignore dispatch errors
        }
      } else {
        showToast((data && data.message) || "Failed to send to notes.", "error");
      }
    } catch (err) {
      showToast(`Failed to send to notes: ${err}`, "error");
    }
  };
  // Filters state
  const [appliedFilters, setAppliedFilters] = useState<AppliedFilter[]>([]);
  const [isApplyingFilters, setIsApplyingFilters] = useState(false);

  // Background Correction ("BG Corr") state
  const [isBGCorrActive, setIsBGCorrActive] = useState(false);
  const [bgCorrPoints, setBgCorrPoints] = useState<
    {
      x: number;
      y: number;
      z?: number;
      row_idx?: number;
      col_idx?: number;
    }[]
  >([]);
  const [is3DMode, setIs3DMode] = useState(false);
  const [bgCorrMode, setBgCorrMode] = useState<
    "constant" | "linear" | "row_mean" | "col_mean" | "plane"
  >("constant");
  const [viewResetCount, setViewResetCount] = useState(0);
  const plotContainerRef = useRef<HTMLDivElement>(null);

  // Hover states for modal buttons to show paint overlay when Shift is held
  const [hoverAppearanceBtn, setHoverAppearanceBtn] = useState(false);
  const [hoverFiltersBtn, setHoverFiltersBtn] = useState(false);

  // LineCut state
  const [isLineCutActive, setIsLineCutActive] = useState(false);
  // The mode names the fixed axis: x is vertical and y is horizontal.
  const [lineCutAxis, setLineCutAxis] = useState<LineCutMode | null>(null);
  const [obliqueStart, setObliqueStart] = useState<CutPoint | null>(null);
  const [lineCutPreviewJson, setLineCutPreviewJson] = useState<PlotlyJSON | null>(null);
  // A right-click holds the cut where it is until the next right-click.
  const [isLineCutLocked, setIsLineCutLocked] = useState(false);
  const [hoverData, setHoverData] = useState<{
    x: number;
    y: number;
    xIndex: number;
    yIndex: number;
  } | null>(null);
  const lastLineCutAxisDomainsRef = useRef<{ x: number[]; y: number[] }>({
    x: [],
    y: [],
  });
  const lastHoverDataRef = useRef<{
    x: number;
    y: number;
    xIndex: number;
    yIndex: number;
  } | null>(null);
  const lastLineCutAxisRef = useRef<LineCutMode | null>(null);
  // A live heat map's cut can follow its newest measured line.
  const [isFollowingFrontier, setIsFollowingFrontier] = useState(false);
  const frontierRef = useRef<Frontier | null>(null);
  const isLivePlot =
    plotConfig?.source === "memory" || plotStatus === "live" || plotStatus === "paused";
  const stopFollowingFrontier = useCallback(() => {
    setIsFollowingFrontier(false);
    frontierRef.current = null;
  }, []);

  useEffect(() => {
    if (isLivePlot || !isFollowingFrontier) return;
    stopFollowingFrontier();
    setIsLineCutLocked(false);
  }, [isFollowingFrontier, isLivePlot, stopFollowingFrontier]);

  const shiftHeld = usePainterStore((s) => s.shiftHeld);

  const dispatchPlotWidthPreset = useCallback(
    (percent: number) => {
      try {
        if (!plotConfig?.id) return;
        window.dispatchEvent(
          new CustomEvent("plot-size-preset", {
            detail: { id: plotConfig.id, percent },
          }),
        );
      } catch {
        // ignore resize dispatch errors
      }
    },
    [plotConfig?.id],
  );

  useEffect(() => {
    if (lineCutAxis) {
      lastLineCutAxisRef.current = lineCutAxis;
    }
  }, [lineCutAxis]);

  const resolvedLineCutAxis = lineCutAxis ?? lastLineCutAxisRef.current ?? ("y" as const);

  useEffect(() => {
    if (!isLineCutActive) setObliqueStart(null);
  }, [isLineCutActive]);

  const measuredAxisMessage = useStableCallback((): string | null => {
    const axes = (customizedPlotJson.layout as { meta?: { qimchi_axes?: QimchiAxesMeta } })?.meta
      ?.qimchi_axes;
    return axes?.x?.dependent || axes?.y?.dependent
      ? "An oblique cut needs both axes to be swept, and one of this heat map's axes is measured."
      : null;
  });

  // An FFT or Radon transform replaces the axes, so a cut could not be traced back to the data.
  const hasNewAxes = Boolean(
    (customizedPlotJson.layout as { meta?: { qimchi_new_axes?: boolean } })?.meta?.qimchi_new_axes,
  );
  const newAxesMessage = useStableCallback((): string | null =>
    hasNewAxes
      ? "LineCut is not available on an FFT or Radon transform. Remove that filter to cut the data."
      : null,
  );

  useEffect(() => {
    if (!hasNewAxes || !isLineCutActive) return;
    setIsLineCutActive(false);
    setLineCutAxis(null);
    setLineCutPreviewJson(null);
  }, [hasNewAxes, isLineCutActive]);

  const selectLineCutMode = useStableCallback((mode: LineCutMode) => {
    const refusal = mode === "oblique" ? measuredAxisMessage() : null;
    if (refusal) {
      showToast(refusal, "warning");
      return;
    }
    stopFollowingFrontier();
    setLineCutAxis(mode);
    setObliqueStart(null);
    setLineCutPreviewJson(null);
  });

  // Route the global X/Y/O shortcuts to the active LineCut plot.
  useEffect(() => {
    if (!isLineCutActive) return;

    const handleKeyDown = (e: KeyboardEvent) => {
      if (
        e.ctrlKey ||
        e.metaKey ||
        e.altKey ||
        e.shiftKey ||
        e.target instanceof HTMLInputElement ||
        e.target instanceof HTMLTextAreaElement ||
        e.target instanceof HTMLSelectElement ||
        (e.target as HTMLElement).isContentEditable
      ) {
        return;
      }
      const key = e.key.toLowerCase();
      if (key === "x") selectLineCutMode("y");
      else if (key === "y") selectLineCutMode("x");
      else if (key === "o") selectLineCutMode("oblique");
      else if (key === "escape") {
        setIsLineCutActive(false);
        setLineCutAxis(null);
        setLineCutPreviewJson(null);
      }
    };

    window.addEventListener("keydown", handleKeyDown);
    return () => {
      window.removeEventListener("keydown", handleKeyDown);
    };
  }, [isLineCutActive, selectLineCutMode]);

  // Activating another plot ends this plot's LineCut session.
  const activeLineCutPlot = useLineCutStore((state) => state.activePlotId);
  const lineCutOwnerId = plotConfig?.id ?? null;
  useEffect(() => {
    const { activePlotId, setActivePlot } = useLineCutStore.getState();
    if (isLineCutActive) setActivePlot(lineCutOwnerId);
    else if (activePlotId === lineCutOwnerId) setActivePlot(null);
  }, [isLineCutActive, lineCutOwnerId]);
  useEffect(() => {
    if (isLineCutActive && activeLineCutPlot && activeLineCutPlot !== lineCutOwnerId) {
      setIsLineCutActive(false);
      setLineCutAxis(null);
      setLineCutPreviewJson(null);
    }
    // Local toggles perform their own cleanup.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeLineCutPlot]);
  useEffect(
    () => () => {
      const { activePlotId, setActivePlot } = useLineCutStore.getState();
      if (activePlotId === lineCutOwnerId) setActivePlot(null);
    },
    [lineCutOwnerId],
  );

  // Reuse curve samples across pointer updates until the preview changes.
  const lineCutSamples = useMemo(
    () => ({
      x: toNumericArray(lineCutPreviewJson?.data?.[0]?.x),
      y: toNumericArray(lineCutPreviewJson?.data?.[0]?.y),
    }),
    [lineCutPreviewJson],
  );
  const lineCutMarkers = useLineCutMarkers({
    plotId: lineCutOwnerId,
    preview: lineCutPreviewJson,
    active: isLineCutActive,
    enabled: resolvedLineCutAxis !== "oblique",
    notify: showToast,
  });

  // Ref to track isApplyingFilters for effects that shouldn't re-run when this flag changes
  const isApplyingFiltersRef = useRef<boolean>(isApplyingFilters);

  useEffect(() => {
    isApplyingFiltersRef.current = isApplyingFilters;
  }, [isApplyingFilters]);

  // Sliders state
  const [sliderConfig, setSliderConfig] = useState<Record<string, SliderConfig>>({});
  // Track the last applied slider values to avoid unnecessary updates
  const lastAppliedSliders = useRef<Record<string, SliderConfig>>({});

  // Dataset update error state
  const [datasetUpdateError, setDatasetUpdateError] = useState<string | null>(null);

  const displayStatus: PlotLiveStatus = datasetUpdateError ? "error" : plotStatus;

  const statusLabel: Record<PlotLiveStatus, string> = {
    live: "Live",
    paused: "Paused",
    error: "Error",
    completed: "Completed",
  };

  const statusClass: Record<PlotLiveStatus, string> = {
    live: "bg-emerald-500 animate-pulse",
    paused: "bg-amber-400",
    error: "bg-red-500",
    completed: "bg-sky-500",
  };

  // Track previous fpath to detect dataset changes
  const prevFpathRef = useRef<string | undefined>(undefined);

  // State to track if axes are swapped (per-plot)
  const [areAxesSwapped, setAreAxesSwapped] = useState(false);

  // Persistence hook
  const {
    getPlotState,
    setPlotAppearance,
    setPlotFilters,
    setPlotPresetLink,
    setPlotSliders,
    setPlotAxesSwapped,
  } = usePlotStore();
  const presetLinkId = usePlotStore((state) =>
    plotConfig?.id ? (state.plotStates[plotConfig.id]?.filter_preset_id ?? null) : null,
  );

  const getClosestIndex = useCallback(
    (axisValues: number[], target: number, fallback: number): number => {
      if (!axisValues.length || !Number.isFinite(target)) {
        return Math.max(0, fallback);
      }

      let bestIdx = 0;
      let bestDelta = Infinity;
      for (let i = 0; i < axisValues.length; i++) {
        const delta = Math.abs(axisValues[i] - target);
        if (delta < bestDelta) {
          bestDelta = delta;
          bestIdx = i;
        }
      }
      return bestIdx;
    },
    [],
  );

  const buildLineCutPreview = useStableCallback(
    (
      pointX: number,
      pointY: number,
      fallbackXIndex: number,
      fallbackYIndex: number,
      override?: { axis: LineCutMode; label: string },
    ): PlotlyJSON | null => {
      const heatmapTrace = (customizedPlotJson.data || []).find(
        (t) => t.type === "heatmap",
      ) as unknown as Record<string, unknown> | undefined;
      if (!heatmapTrace?.["z"]) return null;

      const xArr = toNumericArray(heatmapTrace["x"] || customizedPlotJson.layout?.xaxis?.tickvals);
      const yArr = toNumericArray(heatmapTrace["y"] || customizedPlotJson.layout?.yaxis?.tickvals);
      lastLineCutAxisDomainsRef.current = { x: xArr, y: yArr };
      const zRows = toNumeric2DArray(heatmapTrace["z"]);
      if (zRows.length === 0) return null;

      const activeAxis = override?.axis ?? lineCutAxis ?? lastLineCutAxisRef.current;
      if (!activeAxis) return null;
      lastLineCutAxisRef.current = activeAxis;

      const xIndex = getClosestIndex(xArr, pointX, fallbackXIndex);
      const yIndex = getClosestIndex(yArr, pointY, fallbackYIndex);

      const getTitleText = (axis: any) => {
        if (!axis?.title) return "";
        if (typeof axis.title === "string") return axis.title;
        return axis.title.text || "";
      };

      const getZTitle = () => {
        const annotation = (customizedPlotJson.layout.annotations as any[])?.find(
          (item: any) => item?.name === COLORBAR_TITLE_ANNOTATION_NAME,
        );
        if (annotation?.text) return annotation.text;
        const coloraxis = (customizedPlotJson.layout as any)?.coloraxis;
        if (coloraxis?.colorbar?.title?.text) return coloraxis.colorbar.title.text;
        return "Intensity";
      };

      const units = unitMetaFromLayout(customizedPlotJson.layout);
      const heatmapAxes =
        (customizedPlotJson.layout as { meta?: { qimchi_axes?: QimchiAxesMeta } })?.meta
          ?.qimchi_axes ?? {};
      const axisName = (axis: "x" | "y") =>
        (units[axis] as { label?: string } | undefined)?.label || axis.toUpperCase();
      const axisValue = (axis: "x" | "y", value: number) =>
        engineeringFormatter(units[axis] as AxisUnitMeta | undefined, [value])(value);

      let slice: number[];
      let coords: number[];
      let title: string;
      // Plot the preview against the heat-map axis traversed by the cut.
      let alongAxis: "x" | "y";
      if (activeAxis === "oblique") {
        if (!obliqueStart) return null;
        const end = { x: pointX, y: pointY };
        if (end.x === obliqueStart.x && end.y === obliqueStart.y) return null;
        const cut = sampleLineCut(zRows, xArr, yArr, obliqueStart, end);
        alongAxis = cutPlotAxis(xArr, yArr, obliqueStart, end);
        slice = cut.values;
        coords = alongAxis === "x" ? cut.x : cut.y;
        title =
          `Cut from (${axisValue("x", obliqueStart.x)}, ${axisValue("y", obliqueStart.y)})` +
          ` to (${axisValue("x", end.x)}, ${axisValue("y", end.y)})`;
      } else {
        slice = activeAxis === "x" ? zRows.map((row) => row[xIndex]) : zRows[yIndex] || [];
        alongAxis = activeAxis === "x" ? "y" : "x";
        coords = alongAxis === "y" ? yArr : xArr;
        const position =
          activeAxis === "x"
            ? `${axisName("x")} = ${axisValue("x", xArr[xIndex] ?? pointX)}`
            : `${axisName("y")} = ${axisValue("y", yArr[yIndex] ?? pointY)}`;
        title = override ? `${override.label} · ${position}` : `Slice at ${position}`;
      }

      // Pair each value with its coordinate before dropping unmeasured (NaN)
      // points, so a gap does not shift the rest of the line.
      const previewX: number[] = [];
      const previewY: number[] = [];
      slice.forEach((value, i) => {
        if (!Number.isFinite(value)) return;
        previewX.push(coords.length > 0 ? coords[i] : i);
        previewY.push(value);
      });
      if (previewY.length === 0) return null;

      // Copy hover labels and units from the heat map.
      const [xHover, yHover, zHover] = String(heatmapTrace["hovertemplate"] ?? "")
        .replace("<extra></extra>", "")
        .split("<br>");
      const alongHover = alongAxis === "x" ? xHover : yHover?.replace(/%\{y/g, "%{x");
      const valueHover = zHover?.replace(/%\{z/g, "%{y");
      const hovertemplate =
        alongHover && valueHover
          ? `${alongHover}<br>${valueHover}<extra></extra>`
          : "X: %{x:.3~s}<br>Y: %{y:.3~s}<extra></extra>";

      return {
        data: [
          {
            x: previewX,
            y: previewY,
            type: "scatter",
            mode: "lines",
            line: { color: "#2563eb", width: 3 },
            name: "LineCut Preview",
            hovertemplate,
            // Use the heat map's neutral hover colors.
            hoverlabel: { bgcolor: "#444", bordercolor: "#fff", font: { color: "#fff" } },
          },
        ],
        layout: {
          meta: {
            qimchi_units: { x: units[alongAxis], y: units.z },
            // Associate markers with the preview's axis variables.
            qimchi_axes: { x: heatmapAxes[alongAxis], y: heatmapAxes.z },
          },
          title: { text: title, font: { size: 16 * interfaceZoom } },
          uirevision: title,
          margin: { t: 48, r: 20, b: 52, l: 70 },
          xaxis: {
            title: {
              text:
                alongAxis === "y"
                  ? getTitleText(customizedPlotJson.layout?.yaxis)
                  : getTitleText(customizedPlotJson.layout?.xaxis),
              font: { size: 14 * interfaceZoom },
            },
            tickfont: { size: 13 * interfaceZoom },
          },
          yaxis: {
            title: {
              text: getZTitle(),
              font: { size: 14 * interfaceZoom },
            },
            tickfont: { size: 13 * interfaceZoom },
          },
          paper_bgcolor: "rgba(0,0,0,0)",
          plot_bgcolor: "rgba(0,0,0,0)",
        },
        config: { responsive: true, displayModeBar: false },
      };
    },
  );

  // Handle Heatmap Hover for LineCut Preview
  const handlePlotHover = useCallback(
    (event: any) => {
      if (!isLineCutActive || isLineCutLocked || !event.points || !event.points[0]) {
        return;
      }

      const point = event.points[0];

      try {
        let fallbackXIndex = 0;
        let fallbackYIndex = 0;

        if (Array.isArray(point.pointIndex) && point.pointIndex.length >= 2) {
          fallbackYIndex = Number(point.pointIndex[0]) || 0;
          fallbackXIndex = Number(point.pointIndex[1]) || 0;
        } else if (Array.isArray(point.pointNumber) && point.pointNumber.length >= 2) {
          fallbackYIndex = Number(point.pointNumber[0]) || 0;
          fallbackXIndex = Number(point.pointNumber[1]) || 0;
        } else {
          const flatIdx =
            typeof point.pointIndex === "number"
              ? point.pointIndex
              : Number(point.pointNumber) || 0;
          fallbackXIndex = flatIdx;
          fallbackYIndex = flatIdx;
        }

        const pointX = typeof point.x === "number" ? point.x : Number(point.x || 0);
        const pointY = typeof point.y === "number" ? point.y : Number(point.y || 0);

        const nextHoverData = {
          x: pointX,
          y: pointY,
          xIndex: fallbackXIndex,
          yIndex: fallbackYIndex,
        };
        setHoverData(nextHoverData);
        lastHoverDataRef.current = nextHoverData;

        // Low priority, so drawing the preview never holds up the pointer.
        const preview = buildLineCutPreview(pointX, pointY, fallbackXIndex, fallbackYIndex);
        startTransition(() => setLineCutPreviewJson(preview));
      } catch (err: any) {
        console.error("LineCut preview generation error:", err);
      }
    },
    [isLineCutActive, isLineCutLocked, buildLineCutPreview],
  );

  const toggleLineCutLock = useStableCallback((cell: CutPoint) => {
    if (isFollowingFrontier) {
      stopFollowingFrontier();
      setIsLineCutLocked(false);
      return;
    }
    if (isLineCutLocked) {
      setIsLineCutLocked(false);
      return;
    }
    const held = {
      x: cell.x,
      y: cell.y,
      xIndex: getClosestIndex(lineCutCells.xs, cell.x, 0),
      yIndex: getClosestIndex(lineCutCells.ys, cell.y, 0),
    };
    setHoverData(held);
    lastHoverDataRef.current = held;
    try {
      setLineCutPreviewJson(buildLineCutPreview(held.x, held.y, held.xIndex, held.yIndex));
    } catch (err) {
      console.error("LineCut preview generation error:", err);
    }
    setIsLineCutLocked(true);
  });

  // Nothing is left to hold once LineCut ends or an oblique cut loses its start.
  useEffect(() => {
    if (!isLineCutActive || (lineCutAxis === "oblique" && !obliqueStart)) {
      setIsLineCutLocked(false);
    }
  }, [isLineCutActive, lineCutAxis, obliqueStart]);

  // Move the cut to the newest measured line and redraw its preview.
  const followFrontier = useStableCallback(() => {
    const heatmapTrace = (customizedPlotJson.data || []).find((t) => t.type === "heatmap") as
      Record<string, unknown> | undefined;
    if (!heatmapTrace?.["z"]) return;
    const zRows = toNumeric2DArray(heatmapTrace["z"]);
    const frontier = findFrontier(zRows, frontierRef.current);
    if (!frontier) {
      setLineCutPreviewJson(null);
      return;
    }
    frontierRef.current = frontier;
    const xs = toNumericArray(heatmapTrace["x"] || customizedPlotJson.layout?.xaxis?.tickvals);
    const ys = toNumericArray(heatmapTrace["y"] || customizedPlotJson.layout?.yaxis?.tickvals);
    const row = frontier.axis === "row";
    const held = {
      x: row ? (xs[0] ?? 0) : (xs[frontier.index] ?? frontier.index),
      y: row ? (ys[frontier.index] ?? frontier.index) : (ys[0] ?? 0),
      xIndex: row ? 0 : frontier.index,
      yIndex: row ? frontier.index : 0,
    };
    const axis: LineCutMode = row ? "y" : "x";
    setLineCutAxis(axis);
    setObliqueStart(null);
    setHoverData(held);
    lastHoverDataRef.current = held;
    setIsLineCutLocked(true);
    try {
      setLineCutPreviewJson(
        buildLineCutPreview(held.x, held.y, held.xIndex, held.yIndex, {
          axis,
          label: row ? "Newest row" : "Newest column",
        }),
      );
    } catch (err) {
      console.error("LineCut preview generation error:", err);
    }
  });

  useEffect(() => {
    if (isLivePlot && isFollowingFrontier && isLineCutActive) followFrontier();
  }, [isLivePlot, isFollowingFrontier, isLineCutActive, customizedPlotJson, followFrontier]);

  useEffect(() => {
    if (!isLineCutActive) stopFollowingFrontier();
  }, [isLineCutActive, stopFollowingFrontier]);

  // Rebuild the preview at the locked position when the data changes (a live
  // measurement refreshing) or the cut direction is toggled.
  useEffect(() => {
    const hover = lastHoverDataRef.current;
    if (!isLineCutActive || !hover || isFollowingFrontier) return;
    try {
      setLineCutPreviewJson(buildLineCutPreview(hover.x, hover.y, hover.xIndex, hover.yIndex));
    } catch (err) {
      console.error("LineCut preview generation error:", err);
    }
  }, [
    isLineCutActive,
    isFollowingFrontier,
    buildLineCutPreview,
    customizedPlotJson,
    lineCutAxis,
    obliqueStart,
  ]);

  // Clear stale hover coordinates after swaps, except for a followed cut.
  const clearLineCutHover = useCallback(() => {
    frontierRef.current = null;
    if (!isFollowingFrontier) setIsLineCutLocked(false);
    setHoverData(null);
    lastHoverDataRef.current = null;
    setObliqueStart(null);
    setLineCutPreviewJson(null);
  }, [isFollowingFrontier]);

  const handleLineCutClick = useCallback(
    async (event?: Plotly.PlotMouseEvent) => {
      if (!isLineCutActive) return;
      // Plotly reports right-clicks as clicks too; those lock the cut instead.
      if ((event?.event as MouseEvent | undefined)?.button === 2) return;
      const activeAxis = lineCutAxis ?? lastLineCutAxisRef.current;
      // A held cut is kept wherever the click lands.
      const clickedPoint = isLineCutLocked ? undefined : event?.points?.[0];

      let clickSelection: {
        x: number;
        y: number;
        xIndex: number;
        yIndex: number;
      } | null = null;

      if (clickedPoint) {
        const pointX = typeof clickedPoint.x === "number" ? clickedPoint.x : Number(clickedPoint.x);
        const pointY = typeof clickedPoint.y === "number" ? clickedPoint.y : Number(clickedPoint.y);

        if (Number.isFinite(pointX) && Number.isFinite(pointY)) {
          let fallbackXIndex = 0;
          let fallbackYIndex = 0;

          if (Array.isArray(clickedPoint.pointIndex) && clickedPoint.pointIndex.length >= 2) {
            fallbackYIndex = Number(clickedPoint.pointIndex[0]) || 0;
            fallbackXIndex = Number(clickedPoint.pointIndex[1]) || 0;
          } else if (
            Array.isArray(clickedPoint.pointNumber) &&
            clickedPoint.pointNumber.length >= 2
          ) {
            fallbackYIndex = Number(clickedPoint.pointNumber[0]) || 0;
            fallbackXIndex = Number(clickedPoint.pointNumber[1]) || 0;
          }

          const pointObj = clickedPoint as unknown as {
            data?: Record<string, unknown>;
            fullData?: Record<string, unknown>;
          };
          const clickedTrace = pointObj.data ?? pointObj.fullData;

          const xArr = toNumericArray(
            (clickedTrace && clickedTrace["x"]) || customizedPlotJson.layout?.xaxis?.tickvals,
          );
          const yArr = toNumericArray(
            (clickedTrace && clickedTrace["y"]) || customizedPlotJson.layout?.yaxis?.tickvals,
          );

          if (xArr.length || yArr.length) {
            lastLineCutAxisDomainsRef.current = { x: xArr, y: yArr };
          }

          clickSelection = {
            x: pointX,
            y: pointY,
            xIndex: getClosestIndex(xArr, pointX, fallbackXIndex),
            yIndex: getClosestIndex(yArr, pointY, fallbackYIndex),
          };

          setHoverData(clickSelection);
          lastHoverDataRef.current = clickSelection;
        }
      }

      const activeHoverData = clickSelection ?? hoverData ?? lastHoverDataRef.current;

      if (!activeAxis) {
        showToast("LineCut Axis not detected. Hold X or Y and retry.", "warning");
        return;
      }
      if (!activeHoverData) {
        showToast("Hover coordinates not locked. Hover over points and retry.", "warning");
        return;
      }
      if (!onAddPlot) {
        showToast("System error: onAddPlot missing.", "error");
        return;
      }

      if (activeAxis === "oblique") {
        if (!obliqueStart) {
          setObliqueStart({ x: activeHoverData.x, y: activeHoverData.y });
          return;
        }
        if (activeHoverData.x === obliqueStart.x && activeHoverData.y === obliqueStart.y) {
          showToast("The cut starts here, so click somewhere else to end it.", "warning");
          return;
        }
      }

      try {
        showToast("Creating persistent LinePlot...", "info");

        const xVar = plotConfig?.indeps?.[0];
        const yVar = plotConfig?.indeps?.[1];

        if (!xVar || !yVar) {
          showToast(
            `Failed: Missing variables. indeps: ${JSON.stringify(plotConfig?.indeps)}`,
            "error",
          );
          throw new Error("Cannot determine independent variables for cut");
        }

        const normalizeAxisLabel = (label: string): string =>
          label
            .toLowerCase()
            .replace(/\([^)]*\)/g, "")
            .replace(/\s+/g, "")
            .trim();

        const getAxisTitleText = (axis: unknown): string => {
          if (!axis || typeof axis !== "object") return "";
          const axisObj = axis as { title?: string | { text?: string } };
          if (typeof axisObj.title === "string") return axisObj.title;
          if (axisObj.title && typeof axisObj.title === "object") {
            return axisObj.title.text || "";
          }
          return "";
        };

        const xAxisTitle = getAxisTitleText(customizedPlotJson.layout?.xaxis);
        const yAxisTitle = getAxisTitleText(customizedPlotJson.layout?.yaxis);

        const nxTitle = normalizeAxisLabel(xAxisTitle);
        const nyTitle = normalizeAxisLabel(yAxisTitle);
        const nxVar = normalizeAxisLabel(xVar);
        const nyVar = normalizeAxisLabel(yVar);

        const xMatchesXVar = nxTitle && (nxTitle.includes(nxVar) || nxVar.includes(nxTitle));
        const xMatchesYVar = nxTitle && (nxTitle.includes(nyVar) || nyVar.includes(nxTitle));
        const yMatchesXVar = nyTitle && (nyTitle.includes(nxVar) || nxVar.includes(nyTitle));
        const yMatchesYVar = nyTitle && (nyTitle.includes(nyVar) || nyVar.includes(nyTitle));

        const displayXVar =
          xMatchesXVar && !xMatchesYVar
            ? xVar
            : xMatchesYVar && !xMatchesXVar
              ? yVar
              : areAxesSwapped
                ? xVar
                : yVar;

        const displayYVar =
          yMatchesYVar && !yMatchesXVar
            ? yVar
            : yMatchesXVar && !yMatchesYVar
              ? xVar
              : areAxesSwapped
                ? yVar
                : xVar;

        // Convert cuts on a rotated heat map to endpoint-based cuts in source coordinates.
        const layoutMeta = (
          customizedPlotJson.layout as {
            meta?: { qimchi_axes?: QimchiAxesMeta; qimchi_rotation?: RotationMeta };
          }
        )?.meta;
        const rotation = layoutMeta?.qimchi_rotation;
        let cutLine: [CutPoint, CutPoint] | null = null;
        if (activeAxis === "oblique" && obliqueStart) {
          cutLine = [obliqueStart, { x: activeHoverData.x, y: activeHoverData.y }];
        } else if (rotation) {
          const refusal = measuredAxisMessage();
          if (refusal) {
            showToast(refusal, "warning");
            return;
          }
          const { x: xs, y: ys } = lastLineCutAxisDomainsRef.current;
          if (xs.length < 2 || ys.length < 2) {
            throw new Error("the heat map's axes are not known yet");
          }
          cutLine =
            activeAxis === "x"
              ? [
                  { x: activeHoverData.x, y: ys[0] },
                  { x: activeHoverData.x, y: ys[ys.length - 1] },
                ]
              : [
                  { x: xs[0], y: activeHoverData.y },
                  { x: xs[xs.length - 1], y: activeHoverData.y },
                ];
        }

        if (cutLine) {
          const [start, end] = rotation
            ? cutLine.map((point) => unrotatePoint(rotation, point))
            : cutLine;
          const xAxisVar = layoutMeta?.qimchi_axes?.x?.variable ?? displayXVar;
          const yAxisVar = layoutMeta?.qimchi_axes?.y?.variable ?? displayYVar;

          const cutSliders: Record<string, SliderConfig> = { ...sliderConfig };
          delete cutSliders[xAxisVar];
          delete cutSliders[yAxisVar];

          onAddPlot({
            origin: "custom",
            fpath: plotConfig.fpath,
            indeps: [xAxisVar, yAxisVar],
            deps: plotConfig.deps,
            plotType: "LinePlot",
            cut: {
              start: { [xAxisVar]: start.x, [yAxisVar]: start.y },
              end: { [xAxisVar]: end.x, [yAxisVar]: end.y },
            },
            source: plotConfig.source,
            preferredSource: plotConfig.preferredSource,
            slider: cutSliders,
            ...lineCutFilters(appliedFilters),
          });

          setObliqueStart(null);
          showToast(
            `LinePlot created along the cut from (${start.x.toFixed(2)}, ` +
              `${start.y.toFixed(2)}) to (${end.x.toFixed(2)}, ${end.y.toFixed(2)})`,
            "success",
          );
          return;
        }

        const cutVar = activeAxis === "x" ? displayXVar : displayYVar;
        const remainVar = activeAxis === "x" ? displayYVar : displayXVar;
        const cutVal = activeAxis === "x" ? activeHoverData.x : activeHoverData.y;

        // Keep slider editable in the created LinePlot by preserving range/step.
        const sourceCutSlider =
          availableSliders[cutVar] ||
          (sliderConfig[cutVar] && sliderConfig[cutVar].step > 0
            ? sliderConfig[cutVar]
            : undefined);

        const domainForCutVar =
          activeAxis === "x"
            ? lastLineCutAxisDomainsRef.current.x
            : lastLineCutAxisDomainsRef.current.y;

        const domainFallbackSlider: SliderConfig | undefined = (() => {
          if (!domainForCutVar || domainForCutVar.length < 2) {
            return undefined;
          }

          let min = Infinity;
          let max = -Infinity;
          for (const v of domainForCutVar) {
            if (Number.isFinite(v)) {
              if (v < min) min = v;
              if (v > max) max = v;
            }
          }

          if (!Number.isFinite(min) || !Number.isFinite(max) || min === max) {
            return undefined;
          }

          let bestStep = Infinity;
          for (let i = 1; i < domainForCutVar.length; i++) {
            const d = Math.abs(domainForCutVar[i] - domainForCutVar[i - 1]);
            if (d > 0 && d < bestStep) bestStep = d;
          }

          const step =
            Number.isFinite(bestStep) && bestStep > 0
              ? bestStep
              : Math.abs(max - min) / Math.max(domainForCutVar.length - 1, 1);

          return {
            min,
            max,
            step: step > 0 ? step : 0.001,
            value: Math.min(max, Math.max(min, cutVal)),
          };
        })();

        const normalizedCutSlider: SliderConfig = sourceCutSlider
          ? {
              min: sourceCutSlider.min,
              max: sourceCutSlider.max,
              step: sourceCutSlider.step > 0 ? sourceCutSlider.step : 1,
              value: Math.min(sourceCutSlider.max, Math.max(sourceCutSlider.min, cutVal)),
            }
          : domainFallbackSlider || {
              // Final fallback if domain metadata is missing.
              min: cutVal - 1,
              max: cutVal + 1,
              step: 0.001,
              value: cutVal,
            };

        // Keep non-cut sliders but never lock the variable that should remain on x-axis.
        const nextSliders: Record<string, SliderConfig> = { ...sliderConfig };
        delete nextSliders[remainVar];
        nextSliders[cutVar] = normalizedCutSlider;

        onAddPlot({
          // Saved LineCuts are custom plots.
          origin: "custom",
          fpath: plotConfig.fpath,
          indeps: [remainVar],
          deps: plotConfig.deps,
          plotType: "LinePlot",
          source: plotConfig.source,
          preferredSource: plotConfig.preferredSource,
          slider: nextSliders,
          ...lineCutFilters(appliedFilters),
        });

        showToast(`LinePlot created at ${cutVar}=${cutVal.toFixed(2)}`, "success");
      } catch (err: any) {
        showToast(`Failed to create linecut: ${err.message}`, "error");
      }
    },
    [
      isLineCutActive,
      isLineCutLocked,
      lineCutAxis,
      obliqueStart,
      hoverData,
      areAxesSwapped,
      appliedFilters,
      availableSliders,
      customizedPlotJson.layout,
      getClosestIndex,
      measuredAxisMessage,
      onAddPlot,
      plotConfig,
      sliderConfig,
      showToast,
    ],
  );

  // Load persisted state when component mounts or plot config changes
  useEffect(() => {
    if (plotConfig?.id) {
      const plotState = getPlotState(plotConfig.id) as PlotPersistentState | undefined;
      if (plotState) {
        if (plotState.appearance_overrides) {
          setAppearanceOverrideValues(plotState.appearance_overrides);
        } else if (plotState.appearance_settings) {
          // Saved before overrides: keep only what differed from the built-in look.
          setAppearanceOverrideValues(
            diffAppearance(
              mergeAppearanceDefaults(FACTORY_APPEARANCE_SETTINGS, plotState.appearance_settings),
              FACTORY_APPEARANCE_SETTINGS,
            ),
          );
        }
        if (plotState.applied_filters && plotState.applied_filters.length > 0) {
          setAppliedFilters(plotState.applied_filters);
          // Note: Filters will be reapplied by a separate useEffect that watches appliedFilters
        } else {
          setAppliedFilters([]);
        }
        if (plotState.slider_settings) {
          setSliderConfig(plotState.slider_settings);
          // Initialize lastAppliedSliders to prevent "off by one" issues
          lastAppliedSliders.current = { ...plotState.slider_settings };
        }
        if (typeof plotState.axes_swapped === "boolean") {
          setAreAxesSwapped(plotState.axes_swapped);
          onSwapAxesChange?.(plotState.axes_swapped);
        }
      } else {
        // No persisted state, but check if plotConfig has filter or slider settings
        if (plotConfig.filters_order && plotConfig.filters_order.length > 0) {
          // Convert backend filter config to UI filter format
          const filtersFromConfig = plotConfig.filters_order.map((filterName) => ({
            name: filterName,
            options: plotConfig.filters_opts?.[filterName] || {},
          })) as AppliedFilter[];

          console.log("Loaded filters from plot config:", filtersFromConfig);

          setAppliedFilters(filtersFromConfig);
          setPlotFilters(plotConfig.id, filtersFromConfig);
          if (plotConfig.filter_preset_id !== undefined) {
            setPlotPresetLink(plotConfig.id, plotConfig.filter_preset_id);
          }
        }

        if (plotConfig.slider && Object.keys(plotConfig.slider).length > 0) {
          console.log("Loaded sliders from plot config:", plotConfig.slider);
          setSliderConfig(plotConfig.slider);
          lastAppliedSliders.current = { ...plotConfig.slider };
          if (plotConfig.id) {
            setPlotSliders(plotConfig.id, plotConfig.slider);
          }
        }
      }
    }
  }, [
    getPlotState,
    onSwapAxesChange,
    plotConfig?.filters_opts,
    plotConfig?.filters_order,
    plotConfig?.filter_preset_id,
    plotConfig?.id,
    plotConfig?.slider,
    plotType,
    setPlotFilters,
    setPlotPresetLink,
    setPlotSliders,
  ]); // Don't include originalPlotJson to avoid loops

  // Initialize when plotJson prop changes (new plot loaded)
  useEffect(() => {
    if (isApplyingFiltersRef.current) {
      return;
    }

    setOriginalPlotJson(plotJson);
    setBasePlotJson(plotJson);

    // Appearance is applied before customizedPlotJson is rendered.
  }, [plotJson]);

  // Function to apply appearance settings to plotly JSON
  const applyAppearanceSettings = useCallback(
    (originalPlotJson: PlotlyJSON, settings: PlotAppearanceSettings): PlotlyJSON => {
      // Clone metadata without copying large data arrays.
      const updatedPlotJson: PlotlyJSON = { ...originalPlotJson };

      // Apply to data traces
      if (originalPlotJson.data && originalPlotJson.data.length > 0) {
        updatedPlotJson.data = originalPlotJson.data.map((trace: any) => {
          const updatedTrace = { ...trace };

          // Apply heatmap settings
          if (trace.type === "heatmap" && settings.hmap) {
            // If trace is not using a shared coloraxis, set per-trace fallback
            updatedTrace.colorscale = getColorscaleData(settings.hmap.colorscale);
            updatedTrace.reversescale = isReversedColorscale(settings.hmap.colorscale);
            if (settings.hmap.rangevalues) {
              [updatedTrace.zmin, updatedTrace.zmax] = settings.hmap.rangevalues;
              updatedTrace.zauto = false;
            } else if (settings.hmap.rangecolor) {
              // Resolve z bounds from trace limits, then from the data array.
              let zMin = Infinity;
              let zMax = -Infinity;

              // Source 1: backend-provided per-trace zmin/zmax
              if (
                typeof (trace as any).zmin === "number" &&
                typeof (trace as any).zmax === "number" &&
                !isNaN((trace as any).zmin) &&
                !isNaN((trace as any).zmax)
              ) {
                zMin = (trace as any).zmin;
                zMax = (trace as any).zmax;
              } else if (trace.z) {
                // Source 2: scan the z array
                const zData = trace.z as any;
                const isNested =
                  Array.isArray(zData[0]) ||
                  (ArrayBuffer.isView(zData[0]) && !(zData[0] instanceof DataView));

                if (isNested) {
                  for (let i = 0; i < zData.length; i++) {
                    const row = zData[i];
                    for (let j = 0; j < row.length; j++) {
                      const val = +row[j];
                      if (!isNaN(val)) {
                        if (val < zMin) zMin = val;
                        if (val > zMax) zMax = val;
                      }
                    }
                  }
                } else if (Array.isArray(zData) || ArrayBuffer.isView(zData)) {
                  for (let i = 0; i < (zData as any).length; i++) {
                    const val = +(zData as any)[i];
                    if (!isNaN(val)) {
                      if (val < zMin) zMin = val;
                      if (val > zMax) zMax = val;
                    }
                  }
                }
              }

              if (zMin !== Infinity && zMax !== -Infinity) {
                const range = zMax - zMin;
                updatedTrace.zmin = zMin + (range * settings.hmap.rangecolor[0]) / 100;
                updatedTrace.zmax = zMin + (range * settings.hmap.rangecolor[1]) / 100;
                updatedTrace.zauto = false;
              } else {
                // Could not determine data bounds – let Plotly auto-range.
                delete updatedTrace.zmin;
                delete updatedTrace.zmax;
                updatedTrace.zauto = true;
              }
            } else {
              // Remove manual range settings to use auto
              delete updatedTrace.zmin;
              delete updatedTrace.zmax;
              updatedTrace.zauto = true;
            }
          }

          // Preserve sweep colors on measured-vs-measured plots.
          const markerColor = (trace.marker as { color?: unknown } | undefined)?.color;
          const sweepColored = markerColor != null && typeof markerColor !== "string";

          // Apply line settings if trace has line
          if (trace.line || trace.type === "scatter") {
            updatedTrace.mode =
              sweepColored && !settings.line.mode.includes("markers")
                ? "lines+markers"
                : settings.line.mode;
            updatedTrace.line = {
              ...trace.line,
              color: settings.line.color,
              width: settings.line.width,
              dash: settings.line.dash,
              shape: settings.line.shape,
              smoothing: settings.line.smoothing,
            };
            updatedTrace.opacity = settings.line.opacity;
          }

          // Apply marker settings if trace has marker
          if (trace.marker || trace.type === "scatter") {
            updatedTrace.marker = {
              ...trace.marker,
              ...(sweepColored ? {} : { color: settings.marker.color }),
              size: settings.marker.size,
              symbol: settings.marker.symbol,
              opacity: settings.marker.opacity,
            };
          }

          return updatedTrace;
        });
      }

      // Apply to layout - shallow-clone first so property assignments below
      // don't mutate the original layout object.
      if (updatedPlotJson.layout) {
        updatedPlotJson.layout = { ...updatedPlotJson.layout };
        // Ensure layout has required structure
        if (!updatedPlotJson.layout.xaxis) {
          updatedPlotJson.layout.xaxis = {};
        }
        if (!updatedPlotJson.layout.yaxis) {
          updatedPlotJson.layout.yaxis = {};
        }
        // When using heatmaps built by the backend, traces use a shared coloraxis.
        // Update layout.coloraxis so the colorscale actually changes.
        const hasHeatmap = (updatedPlotJson.data || []).some((t: Data) => t.type === "heatmap");
        if (hasHeatmap && settings.hmap) {
          type LayoutWithColorAxis = {
            coloraxis?: {
              colorscale?: unknown;
              cmin?: number;
              cmax?: number;
              [k: string]: unknown;
            };
          };
          const layoutRef = updatedPlotJson.layout as Partial<Layout> & LayoutWithColorAxis;
          const existing = (layoutRef.coloraxis || {}) as NonNullable<
            LayoutWithColorAxis["coloraxis"]
          >;
          const newColoraxis: NonNullable<LayoutWithColorAxis["coloraxis"]> = {
            ...existing,
          };
          // Update scale - use the actual colorscale data array from JSON
          (newColoraxis as { colorscale?: unknown }).colorscale = getColorscaleData(
            settings.hmap.colorscale,
          );
          (newColoraxis as { reversescale?: boolean }).reversescale = isReversedColorscale(
            settings.hmap.colorscale,
          );
          // Update or clear range
          if (settings.hmap.rangevalues) {
            [newColoraxis.cmin, newColoraxis.cmax] = settings.hmap.rangevalues;
            (newColoraxis as Record<string, unknown>).cauto = false;
            (newColoraxis as Record<string, unknown>).autocolorscale = false;
          } else if (settings.hmap.rangecolor) {
            // Resolve global bounds from Plotly, trace limits, then data arrays.
            let combinedMin = Infinity;
            let combinedMax = -Infinity;

            // Source 1: existing Plotly-computed coloraxis bounds in the
            // _original_ (unmodified) plot JSON's layout
            const origLayout = originalPlotJson.layout as any;
            if (
              typeof origLayout?.coloraxis?.cmin === "number" &&
              typeof origLayout?.coloraxis?.cmax === "number" &&
              !isNaN(origLayout.coloraxis.cmin) &&
              !isNaN(origLayout.coloraxis.cmax)
            ) {
              combinedMin = origLayout.coloraxis.cmin;
              combinedMax = origLayout.coloraxis.cmax;
            } else {
              // Source 2 + 3: per-trace zmin/zmax or z-array scan
              (originalPlotJson.data || []).forEach((trace: any) => {
                if (trace.type === "heatmap") {
                  // Source 2: backend-provided per-trace zmin/zmax
                  if (
                    typeof trace.zmin === "number" &&
                    typeof trace.zmax === "number" &&
                    !isNaN(trace.zmin) &&
                    !isNaN(trace.zmax)
                  ) {
                    if (trace.zmin < combinedMin) combinedMin = trace.zmin;
                    if (trace.zmax > combinedMax) combinedMax = trace.zmax;
                  } else if (trace.z) {
                    // Source 3: scan the z array
                    const zData = trace.z as any;
                    const isNested =
                      Array.isArray(zData[0]) ||
                      (ArrayBuffer.isView(zData[0]) && !(zData[0] instanceof DataView));

                    if (isNested) {
                      for (let i = 0; i < zData.length; i++) {
                        const row = zData[i];
                        for (let j = 0; j < row.length; j++) {
                          const val = +row[j];
                          if (!isNaN(val)) {
                            if (val < combinedMin) combinedMin = val;
                            if (val > combinedMax) combinedMax = val;
                          }
                        }
                      }
                    } else if (Array.isArray(zData) || ArrayBuffer.isView(zData)) {
                      for (let i = 0; i < (zData as any).length; i++) {
                        const val = +(zData as any)[i];
                        if (!isNaN(val)) {
                          if (val < combinedMin) combinedMin = val;
                          if (val > combinedMax) combinedMax = val;
                        }
                      }
                    }
                  }
                }
              });
            }

            console.log(
              "[HeatmapRange] combinedMin:",
              combinedMin,
              "combinedMax:",
              combinedMax,
              "rangecolor:",
              settings.hmap.rangecolor,
            );

            if (combinedMin !== Infinity && combinedMax !== -Infinity) {
              const range = combinedMax - combinedMin;
              (newColoraxis as { cmin?: number }).cmin =
                combinedMin + (range * settings.hmap.rangecolor[0]) / 100;
              (newColoraxis as { cmax?: number }).cmax =
                combinedMin + (range * settings.hmap.rangecolor[1]) / 100;
              console.log(
                "[HeatmapRange] Setting cmin:",
                (newColoraxis as any).cmin,
                "cmax:",
                (newColoraxis as any).cmax,
              );
              // Force Plotly to respect our explicit range
              (newColoraxis as Record<string, unknown>).cauto = false;
              (newColoraxis as Record<string, unknown>).autocolorscale = false;
            } else {
              // Could not determine data bounds – fall back to auto-range
              delete (newColoraxis as Record<string, unknown>).cmin;
              delete (newColoraxis as Record<string, unknown>).cmax;
              (newColoraxis as Record<string, unknown>).cauto = true;
              (newColoraxis as Record<string, unknown>).autocolorscale = false;
              console.log(
                "[HeatmapRange] FALLBACK - could not compute data bounds, using auto-range",
              );
            }
          } else {
            // Remove to let Plotly auto-range
            delete (newColoraxis as Record<string, unknown>).cmin;
            delete (newColoraxis as Record<string, unknown>).cmax;
            (newColoraxis as Record<string, unknown>).cauto = true;
            (newColoraxis as Record<string, unknown>).autocolorscale = false;
          }
          layoutRef.coloraxis = newColoraxis as any;
        }

        if (updatedPlotJson.layout.xaxis) {
          updatedPlotJson.layout.xaxis = {
            ...updatedPlotJson.layout.xaxis,
            type: settings.x.maj.type as AxisType,
            showgrid: settings.x.maj.showgrid,
            nticks: settings.x.maj.nticks,
            ...fixedSpacingLayout(settings.x.maj),
            gridcolor: pickedColor(settings.x.maj.gridcolor, "x", "maj", "gridcolor"),
            griddash: settings.x.maj.griddash as Dash,
            gridwidth: settings.x.maj.gridwidth,
            tickcolor: pickedColor(settings.x.maj.tickcolor, "x", "maj", "tickcolor"),
            tickwidth: settings.x.maj.tickwidth,
            ticklen: settings.x.maj.ticklen,
            tickangle: settings.x.maj.tickangle,
            ...exponentLayout(settings.x.maj.type),
            tickformat: "",
            minor: {
              ...(updatedPlotJson.layout.xaxis.minor || {}),
              showgrid: settings.x.min.showgrid,
              nticks: settings.x.min.nticks * settings.x.maj.nticks,
              ticks: settings.x.min.showticks ? ("outside" as const) : ("" as const),
              gridcolor: pickedColor(settings.x.min.gridcolor, "x", "min", "gridcolor"),
              griddash: settings.x.min.griddash as Dash,
              gridwidth: settings.x.min.gridwidth,
              tickcolor: pickedColor(settings.x.min.tickcolor, "x", "min", "tickcolor"),
              tickwidth: settings.x.min.tickwidth,
              ticklen: settings.x.min.ticklen,
            },
          };
        }

        if (updatedPlotJson.layout.yaxis) {
          updatedPlotJson.layout.yaxis = {
            ...updatedPlotJson.layout.yaxis,
            type: settings.y.maj.type as AxisType,
            showgrid: settings.y.maj.showgrid,
            nticks: settings.y.maj.nticks,
            ...fixedSpacingLayout(settings.y.maj),
            gridcolor: pickedColor(settings.y.maj.gridcolor, "y", "maj", "gridcolor"),
            griddash: settings.y.maj.griddash as Dash,
            gridwidth: settings.y.maj.gridwidth,
            tickcolor: pickedColor(settings.y.maj.tickcolor, "y", "maj", "tickcolor"),
            tickwidth: settings.y.maj.tickwidth,
            ticklen: settings.y.maj.ticklen,
            tickangle: settings.y.maj.tickangle,
            ...exponentLayout(settings.y.maj.type),
            tickformat: "",
            minor: {
              ...(updatedPlotJson.layout.yaxis.minor || {}),
              showgrid: settings.y.min.showgrid,
              nticks: settings.y.min.nticks * settings.y.maj.nticks,
              ticks: settings.y.min.showticks ? ("outside" as const) : ("" as const),
              gridcolor: pickedColor(settings.y.min.gridcolor, "y", "min", "gridcolor"),
              griddash: settings.y.min.griddash as Dash,
              gridwidth: settings.y.min.gridwidth,
              tickcolor: pickedColor(settings.y.min.tickcolor, "y", "min", "tickcolor"),
              tickwidth: settings.y.min.tickwidth,
              ticklen: settings.y.min.ticklen,
            },
          };
        }

        // Remove annotations from the retired scientific-notation mode. Fit
        // equations now always use engineering exponents.
        const scientificAnnotationNames = new Set([
          "qimchi-scientific-x-exponent",
          "qimchi-scientific-y-exponent",
        ]);
        const fitEquations = (updatedPlotJson.layout.meta as any)?.qimchi_polyfit;
        const selectedFitEquation = fitEquations?.engineering;
        let existingAnnotations = Array.isArray(updatedPlotJson.layout.annotations)
          ? updatedPlotJson.layout.annotations
              .filter((annotation: any) => !scientificAnnotationNames.has(annotation?.name))
              .map((annotation: any) =>
                annotation?.name === "qimchi-polyfit-equation" &&
                typeof selectedFitEquation === "string"
                  ? { ...annotation, text: selectedFitEquation }
                  : annotation,
              )
          : [];
        const coloraxisBeforeFormatting = (updatedPlotJson.layout as any).coloraxis;
        const nativeColorbarTitle = coloraxisBeforeFormatting?.colorbar?.title?.text;
        if (
          hasHeatmap &&
          !existingAnnotations.some(
            (annotation: any) => annotation?.name === COLORBAR_TITLE_ANNOTATION_NAME,
          ) &&
          typeof nativeColorbarTitle === "string" &&
          nativeColorbarTitle
        ) {
          existingAnnotations.push(createColorbarTitleAnnotation(nativeColorbarTitle));
        }
        updatedPlotJson.layout.annotations = existingAnnotations;

        const unitDefinitions = unitMetaFromLayout(updatedPlotJson.layout);

        for (const axis of ["x", "y"] as const) {
          const axisLayout = updatedPlotJson.layout[`${axis}axis`] as any;
          if (!axisLayout || (axisLayout.type && axisLayout.type !== "linear")) continue;
          const explicitRange = toNumericArray(axisLayout.range);
          const values =
            explicitRange.length >= 2
              ? explicitRange.slice(0, 2)
              : (updatedPlotJson.data || []).flatMap((trace: any) => numericExtent(trace?.[axis]));
          const presentation = engineeringPresentation(
            unitDefinitions[axis],
            values,
            Number(axisLayout.nticks || 5),
            { step: axisLayout.dtick, start: axisLayout.tick0 },
          );
          if (!presentation) continue;
          const divisions = Math.max(1, Math.round(settings[axis].min.nticks));
          updatedPlotJson.layout[`${axis}axis`] = {
            ...axisLayout,
            tickmode: "array",
            tickvals: presentation.tickvals,
            ticktext: presentation.ticktext,
            // With the major ticks fixed, Plotly cannot place minor ones itself.
            minor: {
              ...axisLayout.minor,
              tickmode: "array",
              tickvals: minorTickValues(presentation.tickvals, values, divisions),
            },
            ...(presentation.title === undefined
              ? {}
              : {
                  title: {
                    ...(typeof axisLayout.title === "object" ? axisLayout.title : {}),
                    text: presentation.title,
                  },
                }),
          } as any;
        }

        const coloraxis = (updatedPlotJson.layout as any).coloraxis;
        if (coloraxis?.colorbar) {
          const explicitBounds =
            Number.isFinite(Number(coloraxis.cmin)) && Number.isFinite(Number(coloraxis.cmax))
              ? [Number(coloraxis.cmin), Number(coloraxis.cmax)]
              : [];
          const zValues = explicitBounds.length
            ? explicitBounds
            : (updatedPlotJson.data || []).flatMap((trace: any) => numeric2DExtent(trace?.z));
          const presentation = engineeringPresentation(unitDefinitions.z, zValues, 5);
          const presentationTitle = presentation?.title;
          if (presentationTitle !== undefined) {
            existingAnnotations = existingAnnotations.map((annotation: any) =>
              annotation?.name === COLORBAR_TITLE_ANNOTATION_NAME
                ? // Keep the backend's font size: it is fitted to the title's
                  // length and to the gutter reserved for it, which a prefix
                  // swap does not change.
                  { ...annotation, text: presentationTitle }
                : annotation,
            );
          }
          (updatedPlotJson.layout as any).coloraxis = {
            ...coloraxis,
            colorbar: {
              ...coloraxis.colorbar,
              exponentformat: "none",
              showexponent: "none",
              tickformat: "",
              title: {
                ...(typeof coloraxis.colorbar.title === "object" ? coloraxis.colorbar.title : {}),
                text: "",
              },
              ...(presentation
                ? {
                    tickmode: "array",
                    tickvals: presentation.tickvals,
                    ticktext: presentation.ticktext,
                  }
                : {}),
            },
          };
          updatedPlotJson.layout.annotations = existingAnnotations;
        }
      }

      return updatedPlotJson;
    },
    [],
  );

  // Memoize appearance updates and temporary color-scale previews.
  const [previewColorscale, setPreviewColorscale] = useState<string | null>(null);
  useEffect(() => {
    if (!isAppearanceModalOpen) setPreviewColorscale(null);
  }, [isAppearanceModalOpen]);
  const displayedAppearance = useMemo(
    () =>
      previewColorscale && appearanceSettings.hmap
        ? {
            ...appearanceSettings,
            hmap: { ...appearanceSettings.hmap, colorscale: previewColorscale },
          }
        : appearanceSettings,
    [appearanceSettings, previewColorscale],
  );

  const customizedPlotJsonMemo = useMemo(() => {
    const result = applyAppearanceSettings(basePlotJson, displayedAppearance);
    // console.log(`[PlotWrapper] Calculated new customizedPlotJsonMemo`);
    return result;
  }, [basePlotJson, displayedAppearance, applyAppearanceSettings]);

  // Update customized plot JSON only when memo changes (but not during filter operations)
  // Use React 18's concurrent features to batch updates and prevent intermediate renders
  useEffect(() => {
    // Skip automatic updates during filter operations to prevent race conditions
    if (isApplyingFilters) {
      // console.log(
      //   `[PlotWrapper] Skipping automatic plot update while filters are being applied`
      // );
      return;
    }

    // Use startTransition to mark this as a non-urgent update that can be batched
    // This helps React optimize the rendering and reduces flickering
    startTransition(() => {
      setCustomizedPlotJson(customizedPlotJsonMemo);
    });
  }, [customizedPlotJsonMemo, isApplyingFilters]);

  // Close modals only when plot configuration changes (new plot loaded)
  // Close modals only when loading a completely new plot, not when refreshing the same plot
  useEffect(() => {
    // Keep modals open when slider-driven plot configuration changes.
    // console.log("Plot config changed:", plotConfig?.id);
  }, [plotConfig?.id]);

  // Throttled onUpdateConfig to prevent excessive backend calls
  const throttledUpdateConfig = useRef<ReturnType<typeof setTimeout> | null>(null);

  const configUpdateScheduledRef = useRef(false);
  const transformSequenceRef = useRef(0);

  const handleUpdateConfig = useCallback(
    (config: Partial<PlotConfiguration>) => {
      if (!onUpdateConfig) return;
      configUpdateScheduledRef.current = true;

      // Clear existing timeout
      if (throttledUpdateConfig.current) {
        clearTimeout(throttledUpdateConfig.current);
      }

      // Throttle updates to every 300ms
      throttledUpdateConfig.current = setTimeout(() => {
        onUpdateConfig(config);
      }, 300);
    },
    [onUpdateConfig],
  );

  // Cleanup timeout on unmount
  useEffect(() => {
    return () => {
      if (throttledUpdateConfig.current) {
        clearTimeout(throttledUpdateConfig.current);
      }
    };
  }, []);

  // Compare filters and sliders before reapplying them to a cycled dataset.
  const filtersOrSlidersChanged = useCallback(
    (newFilters: AppliedFilter[], newSliders?: Record<string, SliderConfig>): boolean => {
      // Compare filters
      if (newFilters.length !== appliedFilters.length) {
        return true;
      }

      const filtersChanged = newFilters.some((newFilter, index) => {
        const currentFilter = appliedFilters[index];
        return (
          newFilter.name !== currentFilter?.name ||
          JSON.stringify(newFilter.options) !== JSON.stringify(currentFilter?.options)
        );
      });

      if (filtersChanged) {
        return true;
      }

      // Compare sliders
      if (newSliders) {
        const currentSliderKeys = Object.keys(sliderConfig);
        const newSliderKeys = Object.keys(newSliders);

        if (currentSliderKeys.length !== newSliderKeys.length) {
          return true;
        }

        const slidersChanged = newSliderKeys.some(
          (key) => !sliderConfig[key] || sliderChanged(sliderConfig[key], newSliders[key]),
        );

        return slidersChanged;
      }

      return false;
    },
    [appliedFilters, sliderConfig],
  );

  // Core function that executes filter/slider operations
  const executeFiltersApply = useStableCallback(
    async (
      updateRequest: {
        filters: AppliedFilter[];
        sliders?: Record<string, SliderConfig>;
        swapAxesOverride?: boolean;
        link?: PresetLink;
      } | null,
    ) => {
      if (!updateRequest) return;

      const { filters, sliders, swapAxesOverride, link } = updateRequest;
      const shouldSwapAxes = plotType === "heatmap" && (swapAxesOverride ?? areAxesSwapped);
      // When filters are toggled in quick succession only the latest result may
      // land: an older response arriving last would put the plot back a step.
      const sequence = ++transformSequenceRef.current;
      const transformLatest = async (request: TransformPlotRequest) => {
        const result = await PlotAPI.transformPlot(request);
        if (sequence !== transformSequenceRef.current) throw new SupersededTransformError();
        return result;
      };
      configUpdateScheduledRef.current = false;
      onTransformStart?.();

      // Apply filters locally without reloading the plot or closing the modal.
      // let fallbackTimer: ReturnType<typeof setTimeout> | null = null;

      try {
        setIsApplyingFilters(true);
        // console.log(
        //   `[PlotWrapper] Starting filter application - blocking concurrent operations`
        // );

        console.log("[PlotWrapper] Set isApplyingFilters to true");

        // DON'T update state immediately to prevent flickering
        // Only update state after successful API call with all new data

        // Prepare filters for backend
        const filtersOrder = filters.map((f) => f.name);
        const filtersOpts = filters.reduce(
          (acc, filter) => {
            if (filter.options) {
              acc[filter.name] = filter.options;
            }
            return acc;
          },
          {} as Record<string, unknown>,
        );

        // For filter-only changes, always use filter API even if sliders exist
        // Only use slider path when sliders are actually being changed
        const isSliderChange = sliders && Object.keys(sliders).length > 0;

        // Check if slider values have actually changed from the last applied ones
        const hasSliderValuesChanged =
          isSliderChange &&
          Object.keys(sliders).some((key) =>
            sliderChanged(sliders[key], lastAppliedSliders.current[key]),
          );

        const shouldUseSliderPath =
          hasSliderValuesChanged || (isSliderChange && Object.keys(sliderConfig).length === 0);

        if (shouldUseSliderPath) {
          // Use new slider API for slider changes with filters
          try {
            if (!plotConfig) {
              throw new Error("Plot configuration not available for slider operation");
            }
            if (!activePlotRef) {
              throw new Error("Plot reference not available for transform operation");
            }

            console.log("[PlotWrapper] Starting slider API call");
            const result = await transformLatest({
              plot_ref: activePlotRef,
              filters_order: filtersOrder,
              filters_opts: filtersOpts,
              slider: sliders || sliderConfig,
              swap_xy: shouldSwapAxes,
            });
            console.log("[PlotWrapper] Slider API call completed successfully");

            // Ensure the returned plot JSON has proper structure
            if (!result.plot_json.layout) {
              result.plot_json.layout = {};
            }

            // Batch ALL state updates together to prevent flickering
            const appliedSliderConfig = sliders || sliderConfig;
            const slicedWithAppearance = applyAppearanceSettings(
              result.plot_json,
              appearanceSettings,
            );

            // Update all related state in one batch using concurrent features for smoother updates
            startTransition(() => {
              flushSync(() => {
                setAppliedFilters(filters);
                if (sliders) {
                  setSliderConfig(sliders);
                }
                setBasePlotJson(result.plot_json);
                setCustomizedPlotJson(slicedWithAppearance);
              });
            });

            // Clear loading overlay after a brief delay to ensure smooth transition
            setTimeout(() => {
              // if (fallbackTimer) clearTimeout(fallbackTimer);
              console.log("[PlotWrapper] Clearing isApplyingFilters after successful operation");
              setIsApplyingFilters(false);
            }, 100);
            lastAppliedSliders.current = { ...appliedSliderConfig };

            handleUpdateConfig({
              filters_order: filtersOrder,
              filters_opts: filtersOpts,
              slider: appliedSliderConfig,
            });
            if (result.warnings && result.warnings.length > 0) {
              result.warnings.forEach((warn) => showToast(warn, "warning"));
            } else {
              showToast("Sliders applied successfully", "success");
            }
          } catch (error) {
            if (error instanceof SupersededTransformError) throw error;
            console.error("Error applying sliders:", error);
            showToast("Failed to apply sliders", "error");
          }
        } else {
          // Filter-only changes - use filter API directly
          if (filters.length === 0) {
            // Keep the current slider slice when the last filter is removed.
            const keptSliders = sliders && Object.keys(sliders).length > 0 ? sliders : sliderConfig;
            if (Object.keys(keptSliders).length > 0) {
              // No filters but have sliders - use slider API to get sliced data without filters
              try {
                if (!plotConfig) {
                  throw new Error("Plot configuration not available for slider operation");
                }
                if (!activePlotRef) {
                  throw new Error("Plot reference not available for transform operation");
                }

                const result = await transformLatest({
                  plot_ref: activePlotRef,
                  filters_order: [],
                  filters_opts: {},
                  slider: keptSliders,
                  swap_xy: shouldSwapAxes,
                });

                // Ensure the returned plot JSON has proper structure
                if (!result.plot_json.layout) {
                  result.plot_json.layout = {};
                }

                const slicedWithAppearance = applyAppearanceSettings(
                  result.plot_json,
                  appearanceSettings,
                );

                // Commit the related state without intermediate renders.
                startTransition(() => {
                  flushSync(() => {
                    setAppliedFilters(filters); // This should be empty array for this path
                    setSliderConfig(keptSliders);
                    setBasePlotJson(result.plot_json);
                    setCustomizedPlotJson(slicedWithAppearance);
                  });
                });

                // Clear loading overlay after a brief delay to ensure smooth transition
                setTimeout(() => {
                  setIsApplyingFilters(false);
                }, 100);
                lastAppliedSliders.current = { ...keptSliders };

                showToast(
                  sliders ? "Filters cleared; slider positions preserved" : "Filters cleared",
                  "success",
                );
              } catch (error) {
                if (error instanceof SupersededTransformError) throw error;
                console.error("Error applying sliders after filter reset:", error);
                showToast("Failed to apply sliders after filter reset", "error");
                // Clear loading state on error
                setIsApplyingFilters(false);
              }
            } else {
              // No filters, no sliders. For swapped heatmaps, re-request backend data;
              // otherwise reset to the original local payload.
              if (shouldSwapAxes) {
                if (!activePlotRef) {
                  throw new Error("Plot reference not available for transform operation");
                }

                const result = await transformLatest({
                  plot_ref: activePlotRef,
                  filters_order: [],
                  filters_opts: {},
                  slider: {},
                  swap_xy: true,
                });

                if (!result.plot_json.layout) {
                  result.plot_json.layout = {};
                }

                const swappedWithAppearance = applyAppearanceSettings(
                  result.plot_json,
                  appearanceSettings,
                );

                startTransition(() => {
                  flushSync(() => {
                    setAppliedFilters(filters);
                    setBasePlotJson(result.plot_json);
                    setCustomizedPlotJson(swappedWithAppearance);
                  });
                });

                setTimeout(() => {
                  setIsApplyingFilters(false);
                }, 100);
              } else {
                const resetPlotWithAppearance = applyAppearanceSettings(
                  originalPlotJson,
                  appearanceSettings,
                );

                // Commit the related state without intermediate renders.
                startTransition(() => {
                  flushSync(() => {
                    setAppliedFilters(filters); // This should be empty array
                    if (sliders) {
                      setSliderConfig(sliders);
                    }
                    setBasePlotJson(originalPlotJson);
                    setCustomizedPlotJson(resetPlotWithAppearance);
                  });
                });

                // Clear loading overlay after a brief delay to ensure smooth transition
                setTimeout(() => {
                  setIsApplyingFilters(false);
                }, 100);
              }

              // Only show "Filters cleared" toast if we actually had filters before
              showToast("Filters cleared", "success");
            }

            // Preserve slider values when only filters change.
            handleUpdateConfig({
              filters_order: [],
              filters_opts: {},
              slider: keptSliders,
            });
          } else {
            // Filters changed, sliders did not.
            if (!activePlotRef) {
              throw new Error("Plot reference not available for transform operation");
            }

            console.log("[PlotWrapper] Starting filter API call");
            const result = await transformLatest({
              plot_ref: activePlotRef,
              filters_order: filtersOrder,
              filters_opts: filtersOpts,
              slider: sliders || sliderConfig,
              swap_xy: shouldSwapAxes,
            });
            console.log("[PlotWrapper] Filter API call completed successfully");

            // Batch ALL state updates together to prevent flickering
            // Cast backend response to PlotlyJSON (assume backend contract)
            const filteredPlotJson = result.plot_json as PlotlyJSON;
            const filteredWithAppearance = applyAppearanceSettings(
              filteredPlotJson,
              appearanceSettings,
            );

            // Update all related state in one batch
            setAppliedFilters(filters);
            setBasePlotJson(filteredPlotJson);
            setCustomizedPlotJson(filteredWithAppearance);

            if (result.warnings && result.warnings.length > 0) {
              result.warnings.forEach((warn) => showToast(warn, "warning"));
            }

            handleUpdateConfig({
              filters_order: filtersOrder,
              filters_opts: filtersOpts,
              slider: sliders || sliderConfig,
            });
          }
        }

        // Save to store if available (for persistence)
        if (plotConfig?.id) {
          setPlotFilters(plotConfig.id, filters);
          if (link) setPlotPresetLink(plotConfig.id, link.presetId);
          if (sliders) {
            setPlotSliders(plotConfig.id, sliders);
            // Also update the tracking reference for slider persistence
            lastAppliedSliders.current = { ...sliders };
          }
        }

        // Slider-only changes do not need a filter toast.
        if (filters.length > 0) {
          showToast(`Applied ${filters.length} filter(s)`, "success");
        }

        // Ensure isApplyingFilters is cleared in all success paths
        setTimeout(() => {
          setIsApplyingFilters(false);
        }, 100);
      } catch (error) {
        if (error instanceof SupersededTransformError) return;
        console.error("Error applying filters:", error);
        showToast(
          `Failed to apply filters: ${error instanceof Error ? error.message : "Unknown error"}`,
          "error",
          5000,
        );
        // Clear loading overlay immediately on error
        // if (fallbackTimer) clearTimeout(fallbackTimer);
        console.log("[PlotWrapper] Clearing isApplyingFilters after error");
        setIsApplyingFilters(false);
      }
      // Note: setIsApplyingFilters(false) is now handled in setTimeout for success cases
      if (sequence === transformSequenceRef.current && !configUpdateScheduledRef.current) {
        onTransformEnd?.();
      }
    },
  );

  // A change made while another is still being applied waits here. Only the
  // latest one is kept, since each carries the full filter and slider state.
  const queuedFiltersRef = useRef<{
    filters: AppliedFilter[];
    sliders?: Record<string, SliderConfig>;
    link?: PresetLink;
  } | null>(null);

  // Simplified filter/slider handler with smart comparison to prevent unnecessary operations
  const handleFiltersApply = useStableCallback(
    async (filters: AppliedFilter[], sliders?: Record<string, SliderConfig>, link?: PresetLink) => {
      if (isApplyingFilters) {
        // Preserve the queued preset link across later filter changes.
        const pendingLink = link ?? queuedFiltersRef.current?.link;
        queuedFiltersRef.current = { filters, sliders, link: pendingLink };
        return;
      }

      // Smart comparison to prevent unnecessary operations when values haven't changed
      if (!filtersOrSlidersChanged(filters, sliders)) {
        console.log("[PlotWrapper] Filters/sliders unchanged, skipping operation");
        if (link && plotConfig?.id) setPlotPresetLink(plotConfig.id, link.presetId);
        return;
      }

      console.log("[PlotWrapper] Filters/sliders changed, proceeding with operation");

      // Execute immediately without debouncing to fix refresh loop
      await executeFiltersApply({ filters, sliders, link });
    },
  );

  const handlePresetLinkChange = useStableCallback((presetId: number | null) => {
    if (plotConfig?.id) setPlotPresetLink(plotConfig.id, presetId);
  });

  // Runs after the render that clears isApplyingFilters, so the comparison in
  // handleFiltersApply sees the state the previous operation left behind.
  useEffect(() => {
    const queued = queuedFiltersRef.current;
    if (isApplyingFilters || !queued) return;
    queuedFiltersRef.current = null;
    handleFiltersApply(queued.filters, queued.sliders, queued.link);
  }, [isApplyingFilters, handleFiltersApply]);

  // Function to update the plot's data source without recreating the plot component
  const updateDataSource = useStableCallback(async (newFpath: string) => {
    try {
      if (!plotConfig) return;

      console.log(`[PlotWrapper] Fetching fresh plot data from ${newFpath}`);

      // Clear any previous dataset update errors
      setDatasetUpdateError(null);

      // Create a basic plot request to get the new dataset's plot
      const request = {
        fpaths: [newFpath],
        indeps: plotConfig.indeps,
        deps: plotConfig.deps,
        plotType: plotConfig.plotType,
        cut: plotConfig.cut,
        filters_order: [], // Start with no filters
        filters_opts: {},
        slider: {},
      };

      const response = await PlotAPI.createPlots(request);

      if (response.success && response.plots.length > 0) {
        const newPlot = response.plots[0];
        const nextPlotRef = newPlot.plot_ref || activePlotRef;
        setActivePlotRef(nextPlotRef);

        // Update the original plot JSON with the new dataset
        setOriginalPlotJson(newPlot.plotJson);

        // Update available sliders if they exist
        if (newPlot.slider_config) {
          // Note: We don't update the current slider values, just the available options
          // This preserves the user's slider positions across dataset changes
        }

        // Check if we need to apply filters/sliders
        const hasFiltersOrSliders =
          appliedFilters.length > 0 || Object.keys(sliderConfig).length > 0;
        const shouldSwapAxes = isHeatmapPlot && areAxesSwapped;

        if (hasFiltersOrSliders) {
          console.log(
            `[PlotWrapper] Applying ${appliedFilters.length} filters and ${
              Object.keys(sliderConfig).length
            } sliders to new dataset before display`,
          );

          // Apply filters/sliders immediately to prevent flicker
          // Use the same logic as handleFiltersApply but synchronously
          const filtersOrder = appliedFilters.map((f) => f.name);
          const filtersOpts = appliedFilters.reduce(
            (acc, filter) => {
              if (filter.options) {
                acc[filter.name] = filter.options;
              }
              return acc;
            },
            {} as Record<string, unknown>,
          );

          const isSliderChange = Object.keys(sliderConfig).length > 0;

          try {
            if (isSliderChange) {
              if (!nextPlotRef) {
                throw new Error("Plot reference not available for transform operation");
              }

              // Use unified transform API to apply both filters and sliders
              const result = await PlotAPI.transformPlot({
                plot_ref: nextPlotRef,
                filters_order: filtersOrder,
                filters_opts: filtersOpts,
                slider: sliderConfig,
                swap_xy: shouldSwapAxes,
              });

              if (!result.plot_json.layout) {
                result.plot_json.layout = {};
              }

              const slicedPlotJson = result.plot_json as PlotlyJSON;
              setBasePlotJson(slicedPlotJson);
              const slicedWithAppearance = applyAppearanceSettings(
                slicedPlotJson,
                appearanceSettings,
              );
              setCustomizedPlotJson(slicedWithAppearance);
            } else if (appliedFilters.length > 0) {
              if (!nextPlotRef) {
                throw new Error("Plot reference not available for transform operation");
              }

              // Use unified transform API for filters only
              const result = await PlotAPI.transformPlot({
                plot_ref: nextPlotRef,
                filters_order: filtersOrder,
                filters_opts: filtersOpts,
                slider: {},
                swap_xy: shouldSwapAxes,
              });

              const filteredPlotJson = result.plot_json as PlotlyJSON;
              setBasePlotJson(filteredPlotJson);
              const filteredWithAppearance = applyAppearanceSettings(
                filteredPlotJson,
                appearanceSettings,
              );
              setCustomizedPlotJson(filteredWithAppearance);
            }
          } catch (filterError) {
            console.error(
              `[PlotWrapper] Error applying filters/sliders to new dataset:`,
              filterError,
            );
            // Fall back to /plot/ when transform context is unavailable.
            try {
              const fallbackPlotResponse = await PlotAPI.createPlots({
                fpaths: [newFpath],
                indeps: plotConfig.indeps,
                deps: plotConfig.deps,
                plotType: plotConfig.plotType,
                cut: plotConfig.cut,
                filters_order: filtersOrder,
                filters_opts: filtersOpts,
                slider: isSliderChange ? sliderConfig : {},
              });

              if (fallbackPlotResponse.success && fallbackPlotResponse.plots.length > 0) {
                const fallbackPlot = fallbackPlotResponse.plots[0];
                const fallbackPlotJson = fallbackPlot.plotJson as PlotlyJSON;
                setBasePlotJson(fallbackPlotJson);
                const fallbackWithAppearance = applyAppearanceSettings(
                  fallbackPlotJson,
                  appearanceSettings,
                );
                setCustomizedPlotJson(fallbackWithAppearance);
              } else {
                throw new Error(
                  fallbackPlotResponse.message || "Fallback plot request returned no plots",
                );
              }
            } catch (fallbackError) {
              console.error(`[PlotWrapper] Fallback filtered plot request failed:`, fallbackError);
              // Last-resort fallback to unfiltered plot
              setBasePlotJson(newPlot.plotJson);
              const plotWithAppearance = applyAppearanceSettings(
                newPlot.plotJson,
                appearanceSettings,
              );
              setCustomizedPlotJson(plotWithAppearance);
            }
          }
        } else {
          // No filters/sliders to apply.
          // For swapped heatmaps, fetch swapped data from backend.
          if (shouldSwapAxes && nextPlotRef) {
            const result = await PlotAPI.transformPlot({
              plot_ref: nextPlotRef,
              filters_order: [],
              filters_opts: {},
              slider: {},
              swap_xy: true,
            });
            const swappedPlotJson = result.plot_json as PlotlyJSON;
            setBasePlotJson(swappedPlotJson);
            const plotWithAppearance = applyAppearanceSettings(swappedPlotJson, appearanceSettings);
            setCustomizedPlotJson(plotWithAppearance);
          } else {
            setBasePlotJson(newPlot.plotJson);
            const plotWithAppearance = applyAppearanceSettings(
              newPlot.plotJson,
              appearanceSettings,
            );
            setCustomizedPlotJson(plotWithAppearance);
          }
        }

        console.log(
          `[PlotWrapper] Successfully updated data source to ${newFpath}${
            hasFiltersOrSliders ? " with filters/sliders applied" : ""
          }`,
        );
      } else {
        console.error(`[PlotWrapper] Failed to fetch plot data for ${newFpath}:`, response.message);

        // Check if it's a variable not found error and provide helpful message
        if (
          response.message &&
          (response.message.includes("not found") || response.message.includes("KeyError"))
        ) {
          const missingVars = plotConfig ? [...plotConfig.indeps, ...plotConfig.deps] : [];
          setDatasetUpdateError(
            `Cannot update to new dataset: Variables [${missingVars.join(
              ", ",
            )}] not found in the selected dataset. Please select a dataset that contains these variables or create a new plot.`,
          );
        } else {
          setDatasetUpdateError(
            `Failed to update to new dataset: ${response.message || "Unknown error"}`,
          );
        }
      }
    } catch (error) {
      console.error(`[PlotWrapper] Error updating data source to ${newFpath}:`, error);

      // Provide user-friendly error message for variable compatibility issues
      let errorMessage = "Failed to update to new dataset";
      if (error instanceof Error) {
        if (error.message.includes("not found") || error.message.includes("KeyError")) {
          const missingVars = plotConfig ? [...plotConfig.indeps, ...plotConfig.deps] : [];
          errorMessage = `Cannot update to new dataset: Variables [${missingVars.join(
            ", ",
          )}] not found in the selected dataset. Please select a dataset that contains these variables or create a new plot.`;
        } else {
          errorMessage = `Failed to update to new dataset: ${error.message}`;
        }
      }

      setDatasetUpdateError(errorMessage);
    }
  });

  // Watch for dataset changes and update data source without recreating the plot
  useEffect(() => {
    const currentFpath = plotConfig?.fpath;

    if (isApplyingFilters) {
      console.log(`[PlotWrapper] Skipping dataset update while filters are being applied`);
      return;
    }

    // Initial plot creation has no previous path.
    if (currentFpath && prevFpathRef.current && currentFpath !== prevFpathRef.current) {
      console.log(
        `[PlotWrapper] Dataset path changed from ${prevFpathRef.current} to ${currentFpath}`,
      );
      console.log(`[PlotWrapper] Updating data source to new dataset while preserving UI state`);

      // Update the data source by fetching fresh plot data from the new dataset
      // This preserves all UI state (filters, sliders, modals) while changing the underlying data
      updateDataSource(currentFpath);
    }

    // Always update the ref to track the current fpath
    prevFpathRef.current = currentFpath;
  }, [plotConfig?.fpath, updateDataSource, isApplyingFilters]);

  const handleMaximize = () => {
    setIsMaximized((prev) => !prev);
  };

  const handleAppearanceSettingsOpen = () => {
    usePlotPanelStore.getState().openPanel("appearance", panelPlotId);
  };

  const handleAppearanceSettingsClose = () => {
    usePlotPanelStore.getState().closePanel("appearance", panelPlotId);
  };

  // Filters handlers
  const handleFiltersModalOpen = () => {
    usePlotPanelStore.getState().openPanel("filters", panelPlotId);
  };

  const handleFiltersModalClose = () => {
    usePlotPanelStore.getState().closePanel("filters", panelPlotId);
  };

  // The panel may also move to another plot, so report every change of who it shows.
  const reportedFiltersOpen = useRef(false);
  useEffect(() => {
    if (reportedFiltersOpen.current === isFiltersModalOpen) return;
    reportedFiltersOpen.current = isFiltersModalOpen;
    onFiltersModalOpenChange?.(isFiltersModalOpen);
  }, [isFiltersModalOpen, onFiltersModalOpenChange]);

  const panelPlotLabel = plotConfig?.deps?.join(", ") || plotTitle || "Plot";
  useEffect(() => {
    usePlotPanelStore.getState().registerPlot({
      id: panelPlotId,
      label: panelPlotLabel,
      title: plotTitle || "Plot",
      type: isHeatmapPlot ? "heatmap" : "line",
    });
  }, [panelPlotId, panelPlotLabel, plotTitle, isHeatmapPlot]);
  useEffect(() => () => usePlotPanelStore.getState().unregisterPlot(panelPlotId), [panelPlotId]);

  // Close plot panels when requested by the walkthrough.
  useEffect(() => {
    const closePanels = () => usePlotPanelStore.getState().closeAll();
    window.addEventListener("qimchi:close-plot-panels", closePanels);
    return () => window.removeEventListener("qimchi:close-plot-panels", closePanels);
  }, []);

  useShortcut("escape", () => {
    if (isFiltersModalOpen) {
      handleFiltersModalClose();
    }
    if (isAppearanceModalOpen) {
      handleAppearanceSettingsClose();
    }
    if (isBGCorrActive) {
      setIsBGCorrActive(false);
      setBgCorrPoints([]);
    }
    if (isLineCutActive) {
      setIsLineCutActive(false);
      setLineCutAxis(null);
      setLineCutPreviewJson(null);
    }
    if (isMaximized) {
      handleMaximize();
    }
  });

  const enterLineCutMode = useCallback(() => {
    if (!isHeatmapPlot || isApplyingFilters) return;
    if (newAxesMessage()) {
      showToast(newAxesMessage()!, "warning");
      return;
    }
    const direction = useSettingsStore.getState().settings.plots.lineCutDirection;
    let mode: LineCutMode = LINE_CUT_MODE_FOR_DIRECTION[direction];
    if (mode === "oblique" && measuredAxisMessage()) mode = "y";
    setIsLineCutActive(true);
    setLineCutAxis(mode);
    lastLineCutAxisRef.current = mode;
    setObliqueStart(null);
    setLineCutPreviewJson(null);
  }, [isHeatmapPlot, isApplyingFilters, measuredAxisMessage, newAxesMessage, showToast]);

  const toggleLineCutMode = useCallback(() => {
    if (isLineCutActive) {
      setIsLineCutActive(false);
      setLineCutAxis(null);
      setLineCutPreviewJson(null);
      return;
    }
    enterLineCutMode();
  }, [isLineCutActive, enterLineCutMode]);

  // Reset handler to clear all filters and appearance modifications
  const handleReset = async () => {
    // Invalidate any filter result still in flight so it cannot land after the reset.
    transformSequenceRef.current += 1;
    queuedFiltersRef.current = null;
    configUpdateScheduledRef.current = false;
    onTransformStart?.();
    try {
      setIsApplyingFilters(true);
      setAreAxesSwapped(false);
      onSwapAxesChange?.(false);

      // Reset state locally
      const defaultSettings = appearanceDefaults;
      setAppearanceOverrideValues({});
      setAppliedFilters([]);
      setSliderConfig({});
      lastAppliedSliders.current = {};

      // Resets zoom and pan through uirevision; remounting the plot would flash it blank.
      setViewResetCount((prev) => prev + 1);

      // Call backend to get a truly fresh plot
      if (plotConfig?.fpath) {
        const request = {
          fpaths: [plotConfig.fpath],
          indeps: plotConfig.indeps,
          deps: plotConfig.deps,
          plotType: plotConfig.plotType,
          cut: plotConfig.cut,
          filters_order: [],
          filters_opts: {},
          slider: {},
        };

        const response = await PlotAPI.createPlots(request);

        if (response.success && response.plots.length > 0) {
          const newPlot = response.plots[0];
          setActivePlotRef(newPlot.plot_ref || activePlotRef);
          setOriginalPlotJson(newPlot.plotJson);
          setBasePlotJson(newPlot.plotJson);

          const resetPlotJson = applyAppearanceSettings(newPlot.plotJson, defaultSettings);
          setCustomizedPlotJson(resetPlotJson);
          showToast("Plot successfully reset to original state", "success");
        } else {
          // Fallback to local reset if API fails
          setBasePlotJson(originalPlotJson);
          const resetPlotJson = applyAppearanceSettings(originalPlotJson, defaultSettings);
          setCustomizedPlotJson(resetPlotJson);
          showToast("Reset locally (backend refresh failed)", "warning");
        }
      }

      // Update backend configuration to clear filters and sliders
      if (handleUpdateConfig) {
        handleUpdateConfig({
          filters_order: [],
          filters_opts: {},
          slider: {},
        });
      }

      // Save to store if available
      if (plotConfig?.id) {
        setPlotAppearance(plotConfig.id, {});
        setPlotFilters(plotConfig.id, []);
        setPlotSliders(plotConfig.id, {});
        setPlotAxesSwapped(plotConfig.id, false);
      }
    } catch (error) {
      console.error("[PlotWrapper] Error during reset:", error);
      showToast("Failed to fully reset plot", "error");
    } finally {
      setIsApplyingFilters(false);
      if (!configUpdateScheduledRef.current) onTransformEnd?.();
    }
  };

  const handleSwapAxes = async () => {
    if (!isHeatmapPlot || isApplyingFilters) return;

    const newSwapped = !areAxesSwapped;
    clearLineCutHover();
    setAreAxesSwapped(newSwapped);
    onSwapAxesChange?.(newSwapped);
    if (plotConfig?.id) {
      setPlotAxesSwapped(plotConfig.id, newSwapped);
    }

    await executeFiltersApply({
      filters: appliedFilters,
      sliders: sliderConfig,
      swapAxesOverride: newSwapped,
    });
  };

  const handleBGCorrToggle = () => {
    if (isBGCorrActive) {
      setIsBGCorrActive(false);
      setBgCorrPoints([]);
    } else {
      // Auto expand the plot for easier selection of points
      if (!isMaximized) {
        setIsMaximized(true);
      }

      setIsBGCorrActive(true);
      setBgCorrPoints([]);
      setBgCorrMode("constant");

      // Focus the plot container so user can immediately interact
      setTimeout(() => {
        plotContainerRef.current?.focus();
      }, 50);

      const msg = isHeatmapPlot
        ? "Heatmap BG Corr active. Pick mode and click plot. Plane mode is WIP."
        : "BG Corr active: Click points on the plot. 1 = Offset, 2 = Linear.";
      showToast(msg, "info");
    }
  };

  // Per-plot keyboard shortcut actions dispatched from Viewer.
  /* eslint-disable react-hooks/exhaustive-deps -- existing inline handler dependencies rebind this listener every render */
  useEffect(() => {
    const handler = (e: Event) => {
      const ce = e as CustomEvent<{
        id?: string;
        action?:
          | "enter-linecut"
          | "open-filters"
          | "open-appearance"
          | "toggle-maximize"
          | "toggle-bgcorr"
          | "swap-axes"
          | "toggle-color-histogram"
          | "reset-plot"
          | "send-to-notes"
          | "export-images"
          | "apply-filters"
          | "follow-newest-line"
          | "leave-linecut";
        filters?: AppliedFilter[];
      }>;

      if (!plotConfig?.id || ce.detail?.id !== plotConfig.id) {
        return;
      }

      const action = ce.detail?.action;
      if (action === "enter-linecut") {
        enterLineCutMode();
      } else if (action === "apply-filters" && ce.detail.filters) {
        handleFiltersApply(ce.detail.filters);
        setPlotFilters(plotConfig.id, ce.detail.filters);
      } else if (action === "follow-newest-line") {
        if (!isLivePlot) return;
        if (!isLineCutActive) enterLineCutMode();
        setIsFollowingFrontier(true);
      } else if (action === "leave-linecut") {
        stopFollowingFrontier();
        setIsLineCutActive(false);
        setLineCutAxis(null);
        setLineCutPreviewJson(null);
      } else if (action === "open-filters") {
        if (isFiltersModalOpen) handleFiltersModalClose();
        else handleFiltersModalOpen();
      } else if (action === "open-appearance") {
        if (isAppearanceModalOpen) handleAppearanceSettingsClose();
        else handleAppearanceSettingsOpen();
      } else if (action === "toggle-maximize") {
        handleMaximize();
      } else if (action === "toggle-bgcorr") {
        handleBGCorrToggle();
      } else if (action === "swap-axes") {
        handleSwapAxes();
      } else if (action === "toggle-color-histogram") {
        if (isHeatmapPlot) toggleColorHistogram();
      } else if (action === "reset-plot") {
        handleReset();
      } else if (action === "send-to-notes") {
        handleSendToNotes();
      } else if (action === "export-images") {
        handleSavePlotImages();
      }
    };

    window.addEventListener("plot-shortcut-action", handler as EventListener);
    return () => window.removeEventListener("plot-shortcut-action", handler as EventListener);
  }, [
    plotConfig?.id,
    enterLineCutMode,
    handleBGCorrToggle,
    handleSwapAxes,
    handleFiltersModalOpen,
    handleAppearanceSettingsOpen,
    handleMaximize,
  ]);
  /* eslint-enable react-hooks/exhaustive-deps */

  const applyBGCorrNow = useStableCallback(async (points: any[]) => {
    if (points.length === 0) return;

    let mode = bgCorrMode;
    // Force constant/linear for LinePlot; for heatmap row_mean/col_mean the
    // backend handles baseline computation — just pass mode + points through.
    if (!isHeatmapPlot) {
      mode = points.length === 1 ? "constant" : "linear";
    }

    const filterName = `bg_corr_${mode}`;

    const newFilter: AppliedFilter = {
      name: filterName,
      options: {
        points,
      },
    };

    const otherFilters = appliedFilters.filter((f) => f.name !== filterName);
    const nextFilters = [...otherFilters, newFilter];

    setAppliedFilters(nextFilters);
    await executeFiltersApply({
      filters: nextFilters,
      sliders: sliderConfig,
    });

    // Keep overlay active but clear markers to avoid squishing/autoscale issues.
    // setIsBGCorrActive(false);
    setBgCorrPoints([]);
  });

  // Visual feedback for BG Corr points
  const plotWithBGMarkers = useMemo(() => {
    let basePlot = customizedPlotJson;

    // If 3D Mode is active for heatmap BG Corr, transform base plot to surface
    if (isBGCorrActive && isHeatmapPlot && is3DMode) {
      basePlot = {
        ...basePlot,
        data: basePlot.data.map((trace: any) => {
          if (trace.type === "heatmap") {
            return {
              ...trace,
              type: "surface",
              scene: "scene1",
            };
          }
          return trace;
        }),
        layout: {
          ...basePlot.layout,
          scene: (basePlot.layout as any).scene || {
            aspectmode: "cube",
            dragmode: "turntable",
            camera: {
              eye: { x: 1.5, y: 1.5, z: 1.5 },
            },
          },
        },
      };
    }

    if (bgCorrPoints.length === 0) return basePlot;

    const markerTrace: any = {
      x: bgCorrPoints.map((p) => p.x),
      y: bgCorrPoints.map((p) => p.y),
      z: bgCorrPoints.map((p) => p.z || 0),
      type: isHeatmapPlot && is3DMode ? "scatter3d" : "scatter",
      mode: "markers",
      marker: {
        color: bgCorrPoints.map((_, i) => (i === bgCorrPoints.length - 1 ? "red" : "#888")),
        size: isHeatmapPlot && is3DMode ? 10 : 10,
        symbol: isHeatmapPlot && is3DMode ? "circle" : "cross",
        line: { color: "white", width: 2 },
      },
      text: bgCorrPoints.map(
        (p, i) =>
          `Pt ${i + 1}: (${p.x.toFixed(2)}, ${p.y.toFixed(2)}${
            p.z !== undefined ? `, Z: ${p.z.toFixed(2)}` : ""
          })`,
      ),
      hoverinfo: "text",
      name: "BG Corr Points",
      showlegend: false,
    };

    if (isHeatmapPlot && is3DMode) {
      markerTrace.scene = "scene1";
      // Don't skip hover if we have text labels
      markerTrace.hoverinfo = "text";

      // Calculate a relative offset to lift markers slightly above the surface
      const zDataArr = (basePlot.data[0] as any)?.z;
      if (Array.isArray(zDataArr)) {
        const flatZ = zDataArr.flat().filter((v: any) => typeof v === "number");
        if (flatZ.length > 0) {
          const zMin = Math.min(...flatZ);
          const zMax = Math.max(...flatZ);
          const zRange = zMax - zMin;
          const offset = zRange * 0.02 || 0.1;
          markerTrace.z = markerTrace.z.map((val: number) => val + offset);
        }
      }
    }

    const traces = [...(basePlot.data || []), markerTrace];

    // Heatmap mode indicators: row/col dotted lines
    if (isHeatmapPlot && !is3DMode && bgCorrPoints.length === 1) {
      const p = bgCorrPoints[0];
      if (bgCorrMode === "row_mean" || bgCorrMode === "col_mean") {
        // Layout shapes do not affect autoscaling.
        const lineShape: any =
          bgCorrMode === "row_mean"
            ? {
                type: "line",
                xref: "paper",
                yref: "y",
                x0: 0,
                x1: 1,
                y0: p.y,
                y1: p.y,
                line: { color: "white", width: 3, dash: "dot" },
              }
            : {
                type: "line",
                xref: "x",
                yref: "paper",
                x0: p.x,
                x1: p.x,
                y0: 0,
                y1: 1,
                line: { color: "white", width: 3, dash: "dot" },
              };

        return {
          ...basePlot,
          data: traces,
          layout: {
            ...basePlot.layout,
            shapes: [...((basePlot.layout as any)?.shapes ?? []), lineShape],
          },
        };
      }
    }

    // LinePlot linear mode: line between 2 points
    if (!isHeatmapPlot && bgCorrPoints.length === 2) {
      const lineTrace: any = {
        x: bgCorrPoints.map((p) => p.x),
        y: bgCorrPoints.map((p) => p.y),
        type: "scatter",
        mode: "lines",
        line: {
          color: "red",
          dash: "dash",
          width: 2,
        },
        name: "BG Corr Line",
        showlegend: false,
      };
      traces.push(lineTrace);
    }

    return {
      ...basePlot,
      data: traces,
    };
  }, [customizedPlotJson, bgCorrPoints, isBGCorrActive, isHeatmapPlot, is3DMode, bgCorrMode]);

  // Keep the LineCut figure/config stable to preserve zoom; draw its guide as
  // an overlay and disable editing so it receives pointer events.
  const plotWithLineCutGuide = useMemo(() => {
    const basePlot = isBGCorrActive ? plotWithBGMarkers : customizedPlotJson;
    if (!isLineCutActive || !isHeatmapPlot) return basePlot;
    return { ...basePlot, config: { ...(basePlot.config || {}), editable: false } };
  }, [isBGCorrActive, plotWithBGMarkers, customizedPlotJson, isLineCutActive, isHeatmapPlot]);

  // Cell centres the guide snaps the pointer to.
  const lineCutCells = useMemo(() => {
    if (!isLineCutActive || !isHeatmapPlot) return { xs: [], ys: [] };
    const trace = (customizedPlotJson.data || []).find((t) => t.type === "heatmap") as
      Record<string, unknown> | undefined;
    const finite = (values: number[]) => values.filter(Number.isFinite);
    return {
      xs: finite(toNumericArray(trace?.["x"])),
      ys: finite(toNumericArray(trace?.["y"])),
    };
  }, [isLineCutActive, isHeatmapPlot, customizedPlotJson]);

  const handlePlotClick = (event: Plotly.PlotMouseEvent) => {
    if (!isBGCorrActive) return;

    const point = event.points[0];

    // Ignore clicks on existing BG markers
    if (point.data.name === "BG Corr Points" || point.data.name === "BG Corr Line") {
      return;
    }

    const x = typeof point.x === "number" ? point.x : Number(point.x);
    const y = typeof point.y === "number" ? point.y : Number(point.y);
    const z = (point as any).z;
    // Plotly heatmap click events expose indices via pointIndex = [row, col].
    // The .row / .col properties do not exist on 2-D heatmap points.
    const rawPointIdx = (point as any).pointIndex;
    const rowIdx = Array.isArray(rawPointIdx) ? rawPointIdx[0] : (point as any).row;
    const colIdx = Array.isArray(rawPointIdx) ? rawPointIdx[1] : (point as any).col;

    if (isNaN(x) || isNaN(y)) {
      showToast("Invalid point data", "error");
      return;
    }

    const newPoint = {
      x,
      y,
      z: typeof z === "number" ? z : undefined,
      row_idx: typeof rowIdx === "number" ? rowIdx : undefined,
      col_idx: typeof colIdx === "number" ? colIdx : undefined,
    };

    if (isHeatmapPlot) {
      if (bgCorrMode === "plane") {
        // Plane needs 3 points, cycle through 3
        setBgCorrPoints((prev) => {
          if (prev.length >= 3) return [newPoint];
          return [...prev, newPoint];
        });
      } else {
        // Other heatmap modes (constant, row_mean, col_mean) only need 1 point
        setBgCorrPoints([newPoint]);
      }
    } else {
      // LinePlot: Cycle selection: 1st click -> Pt1, 2nd click -> Pt2, 3rd click -> Pt1 (reset)
      setBgCorrPoints((prev) => {
        if (prev.length >= 2) return [newPoint];
        return [...prev, newPoint];
      });
    }
  };

  const handleAppearanceSettingsChange = useCallback(
    (newSettings: PlotAppearanceSettings) => {
      const overrides = setAppearanceSettings(newSettings);

      // Save to store if available
      if (plotConfig?.id) {
        setPlotAppearance(plotConfig.id, overrides);
      }

      // The memoized plot reapplies appearance to the latest filtered data.
    },
    [plotConfig?.id, setPlotAppearance, setAppearanceSettings],
  );

  const [isColorHistogramOpen, setIsColorHistogramOpen] = useState(false);
  const showColorHistogram = isColorHistogramOpen && isHeatmapPlot;
  const colorHistogramLogCounts = useSettingsStore(
    (state) => state.settings.plots.colorHistogramLogCounts,
  );
  const toggleColorHistogram = useCallback(() => setIsColorHistogramOpen((open) => !open), []);
  // On narrow cards, overlay the histogram instead of shrinking the plot.
  const [isNarrowCard, setIsNarrowCard] = useState(false);
  useEffect(() => {
    const card = plotContainerRef.current;
    if (!showColorHistogram || !card) return;
    const observer = new ResizeObserver(() => setIsNarrowCard(card.clientWidth < 420));
    observer.observe(card);
    return () => observer.disconnect();
  }, [showColorHistogram, isMaximized]);
  const dockColorHistogram = showColorHistogram && !isNarrowCard;
  // Preview while dragging and persist the range when the handle is released.
  const handleColorRangeChange = useCallback(
    (range: ColorRange, final: boolean) => {
      if (!appearanceSettings.hmap) return;
      const next = {
        ...appearanceSettings,
        hmap: { ...appearanceSettings.hmap, rangecolor: range.percent, rangevalues: range.values },
      };
      if (final) handleAppearanceSettingsChange(next);
      else setAppearanceSettings(next);
    },
    [appearanceSettings, handleAppearanceSettingsChange, setAppearanceSettings],
  );
  const colorHistogram = (
    <ColorRangeHistogram
      plotJson={basePlotJson}
      range={{
        percent: appearanceSettings.hmap?.rangecolor ?? null,
        values: appearanceSettings.hmap?.rangevalues ?? null,
      }}
      colorscale={displayedAppearance.hmap?.colorscale ?? "viridis"}
      logCounts={colorHistogramLogCounts}
      onLogCountsChange={(on) =>
        useSettingsStore.getState().update(["plots", "colorHistogramLogCounts"], on)
      }
      onChange={handleColorRangeChange}
    />
  );
  const colorHistogramButtonLabel = showColorHistogram
    ? "Hide Color Histogram (Z)"
    : "Color Histogram (Z)";

  // Painter interactions (use store selectors)
  const deactivatePainter = usePainterStore((s) => s.deactivate);
  const activateTheme = usePainterStore((s) => s.activateTheme);
  const activateFilter = usePainterStore((s) => s.activateFilter);

  const startThemePaintFromThis = useCallback(() => {
    if (!plotConfig?.id) return;
    activateTheme(plotConfig.id, plotType, appearanceSettings);
    showToast("Theme selected — hold Shift and click target plots to apply", "info");
  }, [activateTheme, plotConfig?.id, plotType, appearanceSettings, showToast]);

  const startFilterPaintFromThis = useCallback(() => {
    if (!plotConfig?.id) return;
    activateFilter(plotConfig.id, plotType, appliedFilters, sliderConfig);
    showToast("Filter selection made — hold Shift and click target plots to apply", "info");
  }, [activateFilter, plotConfig?.id, plotType, appliedFilters, sliderConfig, showToast]);

  const handlePaintTargetClick = useStableCallback(() => {
    const mode = usePainterStore.getState().mode;
    if (!mode || mode === "none") return;

    const sourceType = usePainterStore.getState().sourcePlotType;
    // If source and target types mismatch, show error
    if (sourceType && sourceType !== plotType) {
      showToast("Cannot paint: incompatible plot types", "error");
      if (!usePainterStore.getState().shiftHeld) deactivatePainter();
      return;
    }

    if (mode === "theme") {
      const appearance = usePainterStore.getState().sourceAppearance;
      if (appearance) {
        const normalized = mergeAppearanceDefaults(appearanceDefaults, appearance);
        const overrides = setAppearanceSettings(normalized);
        if (plotConfig?.id) setPlotAppearance(plotConfig.id, overrides);
        showToast("Theme applied", "success");
      }
    } else if (mode === "filter") {
      const filters = usePainterStore.getState().sourceFilters as AppliedFilter[] | undefined;
      const sliders = usePainterStore.getState().sourceSliders as
        Record<string, SliderConfig> | undefined;
      if (filters) {
        // Copy the source filter preset link too.
        const sourceId = usePainterStore.getState().sourcePlotId;
        const sourceLink = sourceId ? getPlotState(sourceId)?.filter_preset_id : undefined;
        handleFiltersApply(filters, sliders, { presetId: sourceLink ?? null });
        if (plotConfig?.id) {
          setPlotFilters(plotConfig.id, filters);
          if (sliders) setPlotSliders(plotConfig.id, sliders);
        }
        showToast("Filters applied", "success");
      }
    }

    if (!usePainterStore.getState().shiftHeld) deactivatePainter();
  });

  const uiRevision = [
    plotConfig?.id,
    plotConfig?.fpath,
    areAxesSwapped,
    appearanceSettings.x.maj.type,
    appearanceSettings.y.maj.type,
    viewResetCount,
  ].join("|");
  const displayedPlotJson = useMemo(
    () => ({
      ...plotWithLineCutGuide,
      layout: { ...plotWithLineCutGuide.layout, uirevision: uiRevision },
    }),
    [plotWithLineCutGuide, uiRevision],
  );

  const maximizedPlotJson = useMemo(() => {
    if (!isMaximized) {
      return {
        ...plotWithLineCutGuide,
        layout: { ...plotWithLineCutGuide.layout, uirevision: uiRevision },
      };
    }

    const layout = { ...(plotWithLineCutGuide.layout ?? {}) } as Record<string, unknown>;
    delete layout.title;

    const margin = layout.margin as Record<string, number> | undefined;
    if (margin?.t !== undefined) {
      // Reclaim the space the title was occupying (backend sets t: 40).
      layout.margin = { ...margin, t: 16 };
    }

    layout.uirevision = uiRevision;
    return { ...plotWithLineCutGuide, layout } as typeof plotWithLineCutGuide;
  }, [isMaximized, plotWithLineCutGuide, uiRevision]);

  const lineCutModes = [
    { mode: "y", key: "X", label: "Horizontal" },
    { mode: "x", key: "Y", label: "Vertical" },
    { mode: "oblique", key: "O", label: "Oblique" },
  ] as const;

  // Reuse the controls beside a maximized heat map and in the Viewer pop-up.
  const lineCutPanel = (view: "full" | "popup") => (
    <>
      <div
        className={`flex items-center gap-2 border-b border-gray-100 bg-gray-50/50 px-2 py-1.5 dark:bg-gray-900/50 ${
          view === "popup" ? "linecut-popup-handle cursor-move" : ""
        }`}
      >
        <div
          role="group"
          aria-label="LineCut direction"
          className="flex items-center overflow-hidden rounded-md border border-gray-200 bg-white dark:bg-gray-800"
        >
          {lineCutModes.map(({ mode, key, label }, index) => (
            <Tooltip
              key={mode}
              position="bottom"
              content={
                mode === "oblique" ? (
                  <span className="block">
                    <span className="block font-semibold">
                      {label} ({key})
                    </span>
                    <span className="mt-1 block text-xs opacity-90">{OBLIQUE_CUT_CAVEAT}</span>
                  </span>
                ) : (
                  `${label} (${key})`
                )
              }
            >
              <button
                type="button"
                onClick={() => selectLineCutMode(mode)}
                aria-pressed={resolvedLineCutAxis === mode}
                aria-label={label}
                className={`flex items-center gap-1 px-2.5 py-1 font-mono text-xs font-bold transition-colors ${
                  index > 0 ? "border-l border-gray-200" : ""
                } ${
                  resolvedLineCutAxis === mode
                    ? "bg-blue-600 text-white"
                    : "text-gray-600 hover:bg-gray-100 qimchi-dark-hover-plain"
                }`}
              >
                {key}
                {mode === "oblique" && (
                  <AlertTriangle
                    size={14}
                    strokeWidth={2.25}
                    className="fill-amber-400 stroke-amber-900 dark:fill-amber-400/15 dark:stroke-amber-400"
                    aria-hidden
                  />
                )}
              </button>
            </Tooltip>
          ))}
        </div>
        {isLivePlot && isFollowingFrontier ? (
          <Tooltip content="Stop following, so the cut follows the pointer again" position="bottom">
            <button
              type="button"
              onClick={() => {
                stopFollowingFrontier();
                setIsLineCutLocked(false);
              }}
              className="qimchi-dark-hover-plain flex items-center gap-1.5 rounded-md border border-emerald-300 bg-emerald-50 px-2 py-0.5 text-xs font-semibold text-emerald-700 hover:bg-emerald-100"
              aria-label="Stop following the newest line"
            >
              <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-emerald-500" aria-hidden />
              {frontierRef.current?.axis === "column" ? "Newest column" : "Newest row"}
            </button>
          </Tooltip>
        ) : isLineCutLocked && !isFollowingFrontier ? (
          <Tooltip content="Unlock, so the cut follows the pointer again" position="bottom">
            <button
              type="button"
              onClick={() => setIsLineCutLocked(false)}
              className="qimchi-dark-hover-plain flex items-center gap-1 rounded-md border border-blue-300 bg-blue-50 px-2 py-0.5 text-xs font-semibold text-blue-700 hover:bg-blue-100"
              aria-label="Unlock the cut"
            >
              <Lock size={12} aria-hidden />
              Locked
            </button>
          </Tooltip>
        ) : (
          lineCutPreviewJson && (
            <span className="truncate text-xs text-gray-500">Right-click to lock the cut</span>
          )
        )}
        <div className="flex-1" />
        {isLivePlot && (
          <Tooltip
            content={
              isFollowingFrontier
                ? "Stop following the newest line"
                : "Follow the newest line as the measurement runs"
            }
            position="bottom"
          >
            <button
              type="button"
              onClick={() => {
                if (isFollowingFrontier) {
                  stopFollowingFrontier();
                  setIsLineCutLocked(false);
                } else {
                  setIsFollowingFrontier(true);
                }
              }}
              aria-pressed={isFollowingFrontier}
              aria-label="Follow the newest line"
              className={`rounded p-1 transition-colors ${
                isFollowingFrontier
                  ? "bg-emerald-100 text-emerald-700 hover:bg-emerald-200"
                  : "qimchi-dark-hover-plain text-gray-500 hover:bg-gray-200 hover:text-gray-700"
              }`}
            >
              <ScanLine size={14} />
            </button>
          </Tooltip>
        )}
        {view === "popup" ? (
          <>
            <Tooltip content="Expand to the full window (M)" position="bottom">
              <button
                type="button"
                onClick={() => setIsMaximized(true)}
                className="qimchi-dark-hover-plain rounded p-1 text-gray-500 hover:bg-gray-200 hover:text-gray-700"
                aria-label="Expand LineCut"
              >
                <Maximize2 size={14} />
              </button>
            </Tooltip>
            <Tooltip content="Leave LineCut (Esc)" position="bottom">
              <button
                type="button"
                onClick={() => setIsLineCutActive(false)}
                className="qimchi-dark-hover-plain rounded p-1 text-gray-500 hover:bg-red-50 hover:text-red-600"
                aria-label="Leave LineCut"
              >
                <X size={14} />
              </button>
            </Tooltip>
          </>
        ) : null}
      </div>

      <div className="flex-1 min-h-0 p-2 relative" data-linecut-panel>
        {lineCutPreviewJson ? (
          <>
            <PlotComponent plotJson={lineCutPreviewJson} compact={view === "popup"} />
            {lineCutMarkers.available && (
              <LineCutMarkerOverlay state={lineCutMarkers} samples={lineCutSamples} />
            )}
          </>
        ) : (
          <div className="absolute inset-0 flex flex-col items-center justify-center gap-3 p-6 text-center">
            <div className="rounded-full bg-blue-50 p-3">
              <Scissors size={22} className="text-blue-400" />
            </div>
            {resolvedLineCutAxis === "oblique" ? (
              <p className="max-w-56 text-xs leading-relaxed text-gray-500">
                {obliqueStart
                  ? "Now click where the cut should end."
                  : "Click the heat map where the cut should start."}
              </p>
            ) : (
              <>
                <p className="text-xs text-gray-500">
                  Click the heat map to add this cut as a line plot, or right-click to lock it in
                  place.
                </p>
                <dl className="grid grid-cols-[auto_auto] items-center gap-x-2 gap-y-1.5 text-xs text-gray-500">
                  {lineCutModes.map(({ key, label }) => (
                    <div key={key} className="contents">
                      <dt>
                        <kbd className="inline-block min-w-5 rounded border border-gray-300 bg-white px-1.5 py-0.5 font-mono text-[0.6875rem] text-gray-700 shadow-sm">
                          {key}
                        </kbd>
                      </dt>
                      <dd className="text-left">{label}</dd>
                    </div>
                  ))}
                </dl>
              </>
            )}
          </div>
        )}
      </div>
      <LineCutMarkerBar state={lineCutMarkers} />
    </>
  );

  // When maximized, render as a modal overlay
  if (isMaximized) {
    return (
      <div
        className="fixed inset-0 z-50 bg-black bg-opacity-50 flex items-center justify-center p-4"
        onClick={handleMaximize}
        data-closes-on-escape
      >
        <div
          className="bg-white rounded-lg shadow-2xl border border-gray-200 overflow-hidden w-full h-full max-h-full"
          onClick={(e) => e.stopPropagation()}
        >
          {/* Header with controls */}
          <div
            className="flex items-center justify-between p-3 bg-gray-50 border-b border-gray-200"
            style={{ height: "52px" }}
          >
            <div className="flex min-w-0 items-baseline gap-3">
              <span className="shrink-0 text-sm font-medium text-gray-700">
                {plotTitle || "Plot"}
              </span>
              {plotSubtitle && (
                <span className="truncate text-xs text-gray-500" title={plotSubtitle}>
                  {plotSubtitle}
                </span>
              )}
            </div>

            <div className="flex items-center gap-1">
              {/* Swap X & Y Axes (heatmaps only) */}
              {isHeatmapPlot && (
                <Tooltip content="Swap X & Y Axes (S)" position="bottom">
                  <button
                    onClick={handleSwapAxes}
                    className={`relative p-1.5 rounded transition-colors duration-150 ${
                      areAxesSwapped
                        ? "bg-blue-100 text-blue-600"
                        : "qimchi-dark-hover-plain hover:bg-gray-200"
                    }`}
                    aria-label="Swap X and Y axes"
                    disabled={isApplyingFilters}
                  >
                    <ArrowLeftRight
                      size={16}
                      className={areAxesSwapped ? "text-blue-600" : "text-gray-600"}
                    />
                  </button>
                </Tooltip>
              )}

              {isHeatmapPlot && (
                <Tooltip content={colorHistogramButtonLabel} position="bottom">
                  <button
                    onClick={toggleColorHistogram}
                    className={`relative p-1.5 rounded transition-colors duration-150 ${
                      showColorHistogram
                        ? "bg-blue-100 text-blue-600"
                        : "qimchi-dark-hover-plain hover:bg-gray-200"
                    }`}
                    aria-label="Color Histogram"
                    aria-pressed={showColorHistogram}
                  >
                    <ChartBarBig
                      size={16}
                      className={showColorHistogram ? "text-blue-600" : "text-gray-600"}
                    />
                  </button>
                </Tooltip>
              )}

              {/* LineCut (Heatmaps only) */}
              {isHeatmapPlot && (
                <Tooltip
                  content={isLineCutActive ? "Leave LineCut (Esc)" : "LineCut (Shift+X)"}
                  position="bottom"
                >
                  <button
                    onClick={toggleLineCutMode}
                    className={`relative p-1.5 rounded transition-colors duration-150 ${
                      isLineCutActive
                        ? "bg-blue-100 text-blue-600 border border-blue-600"
                        : "qimchi-dark-hover-plain hover:bg-gray-200"
                    }`}
                    aria-label="LineCut"
                    disabled={isApplyingFilters}
                  >
                    <ScissorsLineDashed
                      size={16}
                      className={isLineCutActive ? "text-blue-600" : "text-gray-600"}
                    />
                  </button>
                </Tooltip>
              )}

              <div className="w-px h-6 bg-gray-200 mx-1" />

              <Tooltip
                content={
                  isLineCutActive
                    ? "Return to the Viewer with LineCut in a pop-up (M)"
                    : "Restore (M)"
                }
                position="bottom"
              >
                <button
                  onClick={handleMaximize}
                  className="qimchi-dark-hover-plain p-1.5 rounded hover:bg-gray-200 transition-colors duration-150"
                  aria-label="Restore"
                >
                  <Minimize2 size={16} className="text-gray-600" />
                </button>
              </Tooltip>
            </div>
          </div>

          {/* Plot content */}
          <div className="plot-content" style={{ height: "calc(100% - 52px)" }}>
            <div className="flex h-full w-full relative">
              <div
                className={`p-2 ${showDate ? "pb-7" : "pb-0"} h-full relative overflow-hidden ${isSquareMode ? "square-mode" : ""}`}
                style={{
                  width: showColorHistogram
                    ? `calc(${isLineCutActive ? "50%" : "100%"} - 6rem)`
                    : isLineCutActive
                      ? "50%"
                      : "100%",
                  transition: "width 220ms ease-out",
                }}
              >
                <div
                  className="plot-status-badge absolute top-3 left-3 z-20 inline-flex items-center rounded-full border border-gray-200 bg-white/90 p-1 shadow-sm dark:bg-gray-800/90"
                  aria-label={`Status: ${statusLabel[displayStatus]}`}
                  role="status"
                  tabIndex={0}
                >
                  <span
                    aria-hidden="true"
                    className={`block h-3.5 w-3.5 shrink-0 rounded-full border border-black/10 ${statusClass[displayStatus]}`}
                  ></span>
                  <span
                    aria-hidden="true"
                    className="plot-status-label text-xs font-medium text-gray-700 dark:text-gray-200"
                  >
                    {statusLabel[displayStatus]}
                  </span>
                </div>
                {dateBadge}

                <PlotComponent
                  plotJson={maximizedPlotJson}
                  onRelayout={handleRelayout}
                  onHover={handlePlotHover}
                  onClick={
                    isLineCutActive
                      ? handleLineCutClick
                      : isBGCorrActive
                        ? handlePlotClick
                        : undefined
                  }
                />
                {isLineCutActive && isHeatmapPlot && (
                  <LineCutGuide
                    mode={resolvedLineCutAxis}
                    hovered={hoverData}
                    start={obliqueStart}
                    xs={lineCutCells.xs}
                    ys={lineCutCells.ys}
                    locked={isLineCutLocked}
                    onToggleLock={toggleLineCutLock}
                  />
                )}

                {/* BG Corr Controls Overlay (Maximized) */}

                {isBGCorrActive && (
                  <div className="absolute top-16 left-1/2 transform -translate-x-1/2 z-30 flex flex-col items-center gap-3 bg-white/95 dark:bg-gray-800/95 backdrop-blur-md border border-blue-200 px-6 py-4 rounded-[2rem] shadow-2xl animate-in fade-in slide-in-from-top-4 duration-300 min-w-[400px]">
                    <div className="flex items-center justify-between w-full mb-1">
                      <div className="flex items-center gap-2">
                        <div className="flex h-2.5 w-2.5 rounded-full bg-blue-500 animate-pulse" />
                        <span className="text-sm font-bold text-gray-800 uppercase tracking-tight">
                          Background Correction
                        </span>
                      </div>
                      <span className="text-xs font-semibold text-blue-600 bg-blue-50 px-2 py-0.5 rounded-full border border-blue-100">
                        {bgCorrPoints.length} {bgCorrPoints.length === 1 ? "point" : "points"}
                      </span>
                    </div>

                    <div className="flex items-center gap-2 w-full">
                      {isHeatmapPlot ? (
                        <div className="flex items-center gap-1.5 p-1 bg-gray-100/80 dark:bg-gray-700/80 rounded-full w-full">
                          {[
                            {
                              id: "constant",
                              label: "Offset",
                              disabled: false,
                            },
                            {
                              id: "row_mean",
                              label: "Row",
                              disabled: false,
                            },
                            {
                              id: "col_mean",
                              label: "Col",
                              disabled: false,
                            },
                            { id: "plane", label: "Plane", disabled: false },
                          ].map((m) => (
                            <button
                              key={m.id}
                              onClick={() => {
                                if (m.disabled) return;
                                setBgCorrMode(m.id as any);
                                setBgCorrPoints([]);
                                setIs3DMode(false);
                              }}
                              disabled={m.disabled}
                              title={m.disabled ? "WIP" : m.label}
                              className={`flex-1 text-[0.625rem] font-bold py-1.5 px-3 rounded-full transition-all ${
                                bgCorrMode === m.id
                                  ? "bg-white text-blue-700 shadow-sm border border-blue-100"
                                  : m.disabled
                                    ? "text-gray-400 cursor-not-allowed"
                                    : "text-gray-500 hover:text-gray-700"
                              }`}
                            >
                              <span className="inline-flex items-center gap-1 justify-center w-full">
                                {m.label}
                                {m.disabled && <span className="text-[0.5625rem]">WIP</span>}
                              </span>
                            </button>
                          ))}
                        </div>
                      ) : (
                        <div className="text-xs text-gray-500 px-2 italic">
                          Click 1 point for Offset, 2 points for Linear baseline
                        </div>
                      )}
                    </div>

                    <div className="flex items-center gap-3 w-full mt-1">
                      <button
                        onClick={() => applyBGCorrNow(bgCorrPoints)}
                        disabled={
                          bgCorrPoints.length === 0 ||
                          (isHeatmapPlot && bgCorrMode === "plane" && bgCorrPoints.length < 3)
                        }
                        className="qimchi-bg-corr-apply flex-1 bg-blue-600 hover:bg-blue-700 disabled:bg-gray-300 disabled:cursor-not-allowed text-white text-xs font-bold py-2 rounded-full transition-all shadow-md active:scale-[0.98]"
                      >
                        Apply{" "}
                        {isHeatmapPlot
                          ? bgCorrMode.replace("_", " ")
                          : bgCorrPoints.length < 2
                            ? "constant"
                            : "linear"}
                      </button>
                      <button
                        onClick={() => setBgCorrPoints([])}
                        className="qimchi-dark-hover-plain px-4 py-2 hover:bg-gray-100 text-gray-600 text-xs font-bold rounded-full transition-colors"
                      >
                        Clear
                      </button>
                      <button
                        onClick={() => {
                          setIsBGCorrActive(false);
                          setIs3DMode(false);
                          setBgCorrPoints([]);
                        }}
                        className="qimchi-dark-hover-plain px-4 py-2 hover:bg-red-50 text-red-600 text-xs font-bold rounded-full transition-colors"
                      >
                        Cancel
                      </button>
                    </div>
                  </div>
                )}

                {/* Dataset update error overlay */}
                {datasetUpdateError && (
                  <div className="absolute inset-0 flex items-center justify-center bg-white bg-opacity-90 rounded">
                    <div className="max-w-md p-6 text-center">
                      <div className="text-red-600 font-semibold text-lg mb-2">
                        Dataset Update Failed
                      </div>
                      <div className="text-gray-700 text-sm mb-4">{datasetUpdateError}</div>
                      <button
                        onClick={() => setDatasetUpdateError(null)}
                        className="px-4 py-2 bg-red-600 text-white text-sm rounded hover:bg-red-700 transition-colors"
                      >
                        Dismiss
                      </button>
                    </div>
                  </div>
                )}
              </div>

              <SlideOpen open={showColorHistogram} width="6rem" className="relative z-5">
                {colorHistogram}
              </SlideOpen>

              {/* LineCut Side Panel (Maximized) */}
              {isLineCutActive && (
                <div
                  className="h-full bg-white border-l border-gray-200 flex flex-col z-30 transition-all duration-300 animate-in slide-in-from-right"
                  style={{ width: "50%" }}
                >
                  {lineCutPanel("full")}
                </div>
              )}
            </div>
          </div>
        </div>
      </div>
    );
  }

  // Regular view when not maximized
  return (
    <>
      <div
        ref={plotContainerRef}
        className="relative w-full h-full bg-white rounded-lg shadow-md border border-gray-200 overflow-hidden outline-none focus:ring-2 focus:ring-blue-400/50"
        onMouseEnter={() => setIsHovered(true)}
        onMouseLeave={() => setIsHovered(false)}
        onFocus={() => setIsFocusWithin(true)}
        onBlur={(e) => {
          if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setIsFocusWithin(false);
        }}
        tabIndex={0}
        onClick={() => handlePaintTargetClick()}
      >
        {/* Plot content */}
        <div className="plot-content flex">
          {/* Clipped so a plot not yet resized cannot spill under the histogram. */}
          <div
            className={`p-2 ${showDate ? "pb-7" : "pb-0"} relative min-w-0 flex-1 overflow-hidden ${isSquareMode ? "square-mode" : ""}`}
          >
            <div
              className="plot-status-badge absolute top-3 left-3 z-20 inline-flex items-center rounded-full border border-gray-200 bg-white/90 p-1 shadow-sm dark:bg-gray-800/90"
              aria-label={`Status: ${statusLabel[displayStatus]}`}
              role="status"
              tabIndex={0}
            >
              <span
                aria-hidden="true"
                className={`block h-3.5 w-3.5 shrink-0 rounded-full border border-black/10 ${statusClass[displayStatus]}`}
              ></span>
              <span
                aria-hidden="true"
                className="plot-status-label text-xs font-medium text-gray-700 dark:text-gray-200"
              >
                {statusLabel[displayStatus]}
              </span>
            </div>
            {dateBadge}

            <PlotComponent
              plotJson={displayedPlotJson}
              onRelayout={handleRelayout}
              onHover={handlePlotHover}
              onClick={
                isLineCutActive ? handleLineCutClick : isBGCorrActive ? handlePlotClick : undefined
              }
            />
            {isLineCutActive && isHeatmapPlot && (
              <>
                <LineCutGuide
                  mode={resolvedLineCutAxis}
                  hovered={hoverData}
                  start={obliqueStart}
                  xs={lineCutCells.xs}
                  ys={lineCutCells.ys}
                  locked={isLineCutLocked}
                  onToggleLock={toggleLineCutLock}
                />
                <LineCutPopup anchorRef={plotContainerRef}>{lineCutPanel("popup")}</LineCutPopup>
              </>
            )}

            {/* BG Corr Controls Overlay */}

            {isBGCorrActive && (
              <div className="absolute top-12 left-1/2 transform -translate-x-1/2 z-30 flex items-center gap-2 bg-white/95 dark:bg-gray-800/95 backdrop-blur-md border border-blue-200 px-3 py-2 rounded-full shadow-xl animate-in fade-in slide-in-from-top-2 duration-300">
                <span className="text-[0.625rem] font-bold text-blue-600 px-1 uppercase tracking-wider">
                  {bgCorrPoints.length === 0
                    ? "Pick Points"
                    : `${bgCorrPoints.length} Pt${bgCorrPoints.length > 1 ? "s" : ""}`}
                </span>

                <div className="flex items-center gap-1">
                  <button
                    onClick={() => applyBGCorrNow(bgCorrPoints)}
                    disabled={bgCorrPoints.length === 0}
                    className="qimchi-bg-corr-apply bg-blue-600 hover:bg-blue-700 disabled:bg-gray-300 disabled:cursor-not-allowed text-white text-[0.625rem] font-bold px-2.5 py-1 rounded-full transition-all active:scale-95"
                  >
                    Apply
                  </button>
                  <button
                    onClick={() => setIsBGCorrActive(false)}
                    className="qimchi-dark-hover-plain hover:bg-red-50 text-red-600 text-[0.625rem] font-bold px-2 py-1 rounded-full transition-colors"
                  >
                    Cancel
                  </button>
                </div>
              </div>
            )}

            {/* Dataset update error overlay */}
            {datasetUpdateError && (
              <div className="absolute inset-0 flex items-center justify-center bg-white bg-opacity-90 rounded">
                <div className="max-w-md p-6 text-center">
                  <div className="text-red-600 font-semibold text-lg mb-2">
                    Dataset Update Failed
                  </div>
                  <div className="text-gray-700 text-sm mb-4">{datasetUpdateError}</div>
                  <button
                    onClick={() => setDatasetUpdateError(null)}
                    className="px-4 py-2 bg-red-600 text-white text-sm rounded hover:bg-red-700 transition-colors"
                  >
                    Dismiss
                  </button>
                </div>
              </div>
            )}
          </div>
          {/* The histogram covers the plot while it slides open; the plot is then resized to fit. */}
          <SlideOpen open={dockColorHistogram} width="9rem" className="relative z-5">
            {colorHistogram}
            {/* Room for the side ribbon, which stays open beside the histogram. */}
            <div className="w-12 shrink-0 bg-white" aria-hidden />
          </SlideOpen>
          <div className="pointer-events-none absolute inset-y-0 right-12 z-11 flex">
            <SlideOpen
              open={showColorHistogram && isNarrowCard}
              width="6rem"
              className="pointer-events-auto shadow-lg"
            >
              {colorHistogram}
            </SlideOpen>
          </div>
        </div>

        {/* Loading overlay to prevent flickering during filter/slider operations */}
        {/* {isApplyingFilters && (
          <div className="absolute inset-0 bg-white bg-opacity-75 flex items-center justify-center z-20">
            <div className="text-center">
              <div className="animate-spin rounded-full h-8 w-8 border-b-2 border-blue-600 mx-auto mb-2"></div>
              <p className="text-sm text-gray-600">Applying filters...</p>
            </div>
          </div>
        )} */}

        {/* Sliding Control Panel */}
        <div
          className={`
            absolute top-0 right-0 h-full w-12 bg-white border-l border-gray-200 shadow-lg
            flex flex-col justify-between py-2
            transform transition-[transform,opacity] duration-300 ease-in-out
            ${isHoveredOrFocused || showColorHistogram ? "translate-x-0" : "translate-x-full"}
          `}
          // Stays out while the histogram is open, which sits to its left.
          style={{ zIndex: 10 }}
        >
          {/* Close button at top */}
          <div className="flex justify-center">
            <div className="flex flex-col gap-1 items-center">
              {onClose && (
                <Tooltip content="Close (Del)" position="left">
                  <button
                    onClick={onClose}
                    className="qimchi-dark-hover-plain p-1.5 rounded hover:bg-gray-300 transition-colors"
                    aria-label="Close plot"
                  >
                    <X size={16} className="text-red-600" />
                  </button>
                </Tooltip>
              )}

              {onMoveBy && (
                <Tooltip content="Drag to move" position="left">
                  <button
                    type="button"
                    aria-label="Move plot"
                    onKeyDown={(event) => {
                      const offset = { ArrowLeft: -1, ArrowUp: -1, ArrowRight: 1, ArrowDown: 1 }[
                        event.key
                      ];
                      if (!offset) return;
                      event.preventDefault();
                      onMoveBy(offset);
                    }}
                    className="plot-drag-handle qimchi-dark-hover-plain p-1.5 rounded hover:bg-gray-300 transition-colors cursor-grab active:cursor-grabbing touch-none"
                  >
                    <GripVertical size={16} className="text-gray-600" />
                  </button>
                </Tooltip>
              )}

              {/* Pin: hold this plot on its current measurement while
                  Next/Prev repoints the others. */}
              {onTogglePinned && (
                <Tooltip
                  content={
                    plotConfig?.pinned
                      ? "Unpin - follow Next/Prev again"
                      : "Pin to this measurement (Next/Prev won't change it)"
                  }
                  position="left"
                >
                  <button
                    onClick={() => onTogglePinned(!plotConfig?.pinned)}
                    className={`p-1.5 rounded transition-colors ${
                      plotConfig?.pinned
                        ? "qimchi-dark-hover-plain bg-amber-100 hover:bg-amber-200"
                        : "qimchi-dark-hover-plain hover:bg-gray-300"
                    }`}
                    aria-label={plotConfig?.pinned ? "Unpin plot" : "Pin plot to measurement"}
                    aria-pressed={Boolean(plotConfig?.pinned)}
                  >
                    {plotConfig?.pinned ? (
                      <Pin size={16} className="text-amber-600 fill-amber-500" />
                    ) : (
                      <PinOff size={16} className="text-gray-500" />
                    )}
                  </button>
                </Tooltip>
              )}

              {/* Reset button at the top */}
              <Tooltip content="Reset plot (R)" position="left">
                <button
                  onClick={handleReset}
                  className="qimchi-dark-hover-plain p-1.5 rounded hover:bg-orange-100 hover:text-orange-600 transition-colors duration-150"
                  aria-label="Reset plot"
                >
                  <RotateCcw size={16} className="text-gray-600" />
                </button>
              </Tooltip>
            </div>
          </div>

          {/* Control buttons at bottom */}
          <div className="flex flex-col gap-1 items-center">
            <div className="flex flex-col gap-1 items-center mt-1">
              {isHeatmapPlot && (
                <>
                  <Tooltip content={colorHistogramButtonLabel} position="left">
                    <button
                      onClick={toggleColorHistogram}
                      className={`relative p-1.5 rounded transition-colors duration-150 ${
                        showColorHistogram
                          ? "bg-blue-100 text-blue-600"
                          : "qimchi-dark-hover-plain hover:bg-gray-200"
                      }`}
                      aria-label="Color Histogram"
                      aria-pressed={showColorHistogram}
                    >
                      <ChartBarBig
                        size={16}
                        className={showColorHistogram ? "text-blue-600" : "text-gray-600"}
                      />
                    </button>
                  </Tooltip>

                  <Tooltip content="LineCut Tool (Shift+X)" position="left">
                    <button
                      onClick={toggleLineCutMode}
                      className={`relative p-1.5 rounded transition-colors duration-150 ${
                        isLineCutActive
                          ? "bg-blue-100 text-blue-600 border border-blue-600"
                          : "qimchi-dark-hover-plain hover:bg-gray-200"
                      }`}
                      disabled={isApplyingFilters}
                      aria-label="LineCut Tool"
                    >
                      <ScissorsLineDashed
                        size={16}
                        className={isLineCutActive ? "text-blue-600" : "text-gray-600"}
                      />
                      {isLineCutActive && (
                        <span className="absolute -top-1 -right-1 flex h-2 w-2">
                          <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-blue-400 opacity-75" />
                          <span className="relative inline-flex rounded-full h-2 w-2 bg-blue-500" />
                        </span>
                      )}
                    </button>
                  </Tooltip>

                  <Tooltip content="Swap X & Y Axes (S)" position="left">
                    <button
                      onClick={handleSwapAxes}
                      className={`relative p-1.5 rounded transition-colors duration-150 ${
                        areAxesSwapped
                          ? "bg-blue-100 text-blue-600"
                          : "qimchi-dark-hover-plain hover:bg-gray-200"
                      }`}
                      disabled={isApplyingFilters}
                      aria-label="Swap X and Y axes"
                    >
                      <ArrowLeftRight
                        size={16}
                        className={areAxesSwapped ? "text-blue-600" : "text-gray-600"}
                      />
                    </button>
                  </Tooltip>

                  <div className="my-1 h-px w-6 bg-gray-200" role="separator" />
                </>
              )}

              {/* Appearance Settings */}
              <Tooltip
                content={
                  shiftHeld && hoverAppearanceBtn
                    ? "Paint Appearance (Shift+click)"
                    : "Edit Appearance (A)"
                }
                position="left"
              >
                <button
                  onClick={() => {
                    if (shiftHeld && hoverAppearanceBtn) {
                      // activate painter from this appearance button
                      startThemePaintFromThis();
                    } else if (isAppearanceModalOpen) {
                      handleAppearanceSettingsClose();
                    } else {
                      handleAppearanceSettingsOpen();
                    }
                  }}
                  onMouseEnter={() => setHoverAppearanceBtn(true)}
                  onMouseLeave={() => setHoverAppearanceBtn(false)}
                  className="qimchi-dark-hover-plain relative p-1.5 rounded hover:bg-gray-200 transition-colors duration-150"
                  aria-label="Edit appearance"
                >
                  <Palette
                    size={16}
                    className={`text-${shiftHeld && hoverAppearanceBtn ? "blue-600" : "gray-600"}`}
                  />
                  {shiftHeld && hoverAppearanceBtn && (
                    <span className="absolute -top-1 -left-1">
                      <Paintbrush size={14} className="text-blue-600" />
                    </span>
                  )}
                </button>
              </Tooltip>

              {/* Filters */}
              <Tooltip
                content={
                  shiftHeld && hoverFiltersBtn
                    ? "Paint Filters (Shift+click)"
                    : appliedFilters.length > 0
                      ? // Names only, in the order they are applied -- the full
                        // filter strings live in the modal.
                        `Filters (F): ${appliedFilters.map((f) => filterLabel(f.name)).join(" → ")}`
                      : "Apply Filters & Sliders (F)"
                }
                position="left"
              >
                <button
                  onClick={() => {
                    if (shiftHeld && hoverFiltersBtn) {
                      startFilterPaintFromThis();
                    } else if (isFiltersModalOpen) {
                      handleFiltersModalClose();
                    } else {
                      handleFiltersModalOpen();
                    }
                  }}
                  onMouseEnter={() => setHoverFiltersBtn(true)}
                  onMouseLeave={() => setHoverFiltersBtn(false)}
                  className="qimchi-dark-hover-plain relative p-1.5 rounded hover:bg-gray-200 transition-colors duration-150"
                  aria-label="Edit filters"
                  disabled={isApplyingFilters}
                >
                  <PocketKnife
                    size={16}
                    className={`text-${shiftHeld && hoverFiltersBtn ? "blue-600" : "gray-600"}`}
                  />
                  {appliedFilters.length > 0 && (
                    <span className="absolute -top-1 -right-1 flex items-center gap-1">
                      <span className="font-semibold text-blue-700 text-xs bg-blue-100 rounded-full px-0.5 py-0.5 min-w-[18px] text-center">
                        {appliedFilters.length}
                      </span>
                    </span>
                  )}
                  {shiftHeld && hoverFiltersBtn && (
                    <span className="absolute -top-1 -left-1">
                      <Paintbrush size={14} className="text-blue-600" />
                    </span>
                  )}
                  {isApplyingFilters && (
                    <div className="absolute inset-0 flex items-center justify-center bg-white bg-opacity-75 rounded">
                      <div className="w-3 h-3 border-2 border-blue-500 border-t-transparent rounded-full animate-spin"></div>
                    </div>
                  )}
                </button>
              </Tooltip>

              <RibbonFlyout
                label="Export"
                tooltip="Export (E)"
                icon={<Download size={16} className="text-gray-600" />}
              >
                {(close) => (
                  <>
                    <Tooltip content="Export images (E)" position="top">
                      <button
                        type="button"
                        role="menuitem"
                        onClick={() => {
                          close();
                          void handleSavePlotImages();
                        }}
                        className="qimchi-dark-hover-plain flex items-center gap-1 rounded px-1.5 py-1 hover:bg-gray-100"
                        aria-label="Export images"
                      >
                        <ImageDown size={16} className="text-gray-600" />
                        <span className="text-[0.6875rem] font-medium text-gray-700">Disk</span>
                      </button>
                    </Tooltip>
                    <Tooltip content="Send to Notes (N)" position="top">
                      <button
                        type="button"
                        role="menuitem"
                        onClick={() => {
                          close();
                          void handleSendToNotes();
                        }}
                        className="qimchi-dark-hover-plain flex items-center gap-1 rounded px-1.5 py-1 hover:bg-gray-100"
                        aria-label="Send to Notes"
                      >
                        <ImagePlus size={16} className="text-gray-600" />
                        <span className="text-[0.6875rem] font-medium text-gray-700">Notes</span>
                      </button>
                    </Tooltip>
                    <Tooltip content="Copy as PNG" position="top">
                      <button
                        type="button"
                        role="menuitem"
                        onClick={() => {
                          close();
                          handleCopyToClipboard();
                        }}
                        className="qimchi-dark-hover-plain flex items-center gap-1 rounded px-1.5 py-1 hover:bg-gray-100"
                        aria-label="Copy to clipboard"
                      >
                        <ClipboardCopy size={16} className="text-gray-600" />
                        <span className="text-[0.6875rem] font-medium text-gray-700">Copy</span>
                      </button>
                    </Tooltip>
                  </>
                )}
              </RibbonFlyout>

              <RibbonFlyout
                label="Plot width"
                icon={<RulerDimensionLine size={16} className="text-gray-600" />}
              >
                {(close) =>
                  PLOT_WIDTHS.map((percent) => (
                    <button
                      key={percent}
                      type="button"
                      role="menuitemradio"
                      aria-checked={widthPercent === percent}
                      aria-label={`${percent}% width (this plot)`}
                      onClick={() => {
                        dispatchPlotWidthPreset(percent);
                        close();
                      }}
                      className={`rounded px-1.5 py-0.5 text-[0.6875rem] font-medium ${
                        widthPercent === percent
                          ? "bg-blue-100 text-blue-700"
                          : "qimchi-dark-hover-plain text-gray-700 hover:bg-gray-100"
                      }`}
                    >
                      {percent}
                    </button>
                  ))
                }
              </RibbonFlyout>

              {/* Maximize */}
              <Tooltip content="Maximize (M)" position="left">
                <button
                  onClick={handleMaximize}
                  className="qimchi-dark-hover-plain p-1.5 rounded hover:bg-gray-200 transition-colors duration-150"
                  aria-label="Maximize plot"
                >
                  <Maximize2 size={16} className="text-gray-600" />
                </button>
              </Tooltip>
            </div>
          </div>
        </div>
      </div>

      {/* Appearance Settings Modal */}
      <AppearanceModal
        isOpen={isAppearanceModalOpen}
        onClose={handleAppearanceSettingsClose}
        settings={appearanceSettings}
        defaults={appearanceDefaults}
        onChange={handleAppearanceSettingsChange}
        onPreviewColorscale={setPreviewColorscale}
        plotType={plotType}
        plotTitle={plotTitle}
        plotJson={basePlotJson}
        panelPlotId={panelPlotId}
      />

      {/* Filters Modal */}
      <FiltersModal
        panelPlotId={panelPlotId}
        resetCount={viewResetCount}
        xAxisIsMeasured={xAxisIsMeasured}
        isOpen={isFiltersModalOpen}
        onClose={handleFiltersModalClose}
        onApplyFilters={handleFiltersApply}
        presetId={presetLinkId}
        onPresetLinkChange={handlePresetLinkChange}
        plotType={plotType}
        plotTitle={plotTitle}
        currentFilters={appliedFilters}
        currentSliders={sliderConfig}
        availableSliders={availableSliders}
        onRequestBGCorr={(mode) => {
          handleFiltersModalClose();
          setIsBGCorrActive(true);
          setBgCorrPoints([]);
          setBgCorrMode(mode as any);
          setIs3DMode(false);
          // Focus the plot container so user can immediately interact
          setTimeout(() => {
            plotContainerRef.current?.focus();
          }, 50);

          if (!isMaximized) setIsMaximized(true);

          const msg = isHeatmapPlot
            ? `Heatmap BG Corr active (${mode}). Click plot to select points.`
            : `BG Corr active (${mode}): Click points on the plot.`;
          showToast(msg, "info");
        }}
      />
    </>
  );
};

export default PlotWrapper;
