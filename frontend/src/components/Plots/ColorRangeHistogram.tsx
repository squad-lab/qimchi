import { useDeferredValue, useEffect, useId, useMemo, useRef, useState } from "react";
import { Lock, LockOpen, X } from "lucide-react";

import plotlyColorscales from "./plotly_colorscales_plotlyjs.json";
import Tooltip from "../Tooltip";
import { engineeringFormatter, type AxisUnitMeta } from "../../utils/engineeringFormat";
import {
  FULL_RANGE,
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
  type PercentRange,
  type ValueHistogram,
} from "../../utils/colorHistogram";

type End = "low" | "high";

type HeatmapPlot = {
  data: unknown[];
  layout: unknown;
};

/** A color range stored as percentages, or as absolute values when locked. */
export type ColorRange = {
  percent: PercentRange | null;
  values: [number, number] | null;
};

type Props = {
  /** The plot as filtered, before its appearance is applied. */
  plotJson: HeatmapPlot;
  range: ColorRange;
  colorscale: string;
  logCounts: boolean;
  onLogCountsChange: (on: boolean) => void;
  /** `final` is false for temporary previews while dragging. */
  onChange: (range: ColorRange, final: boolean) => void;
  onClose: () => void;
};

const scales = plotlyColorscales as unknown as Record<string, [number, string][]>;
const FALLBACK_SCALE: [number, string][] = [
  [0, "#e5e7eb"],
  [1, "#374151"],
];
// The color strip spans x 0-10 of the drawing; bars start at BAR_START.
const BAR_START = 14;

const colorStops = (name: string): [number, string][] => {
  const stops = scales[name.toLowerCase().replace(/_r$/, "")] ?? FALLBACK_SCALE;
  return /_r$/i.test(name)
    ? stops.map(([position, color]): [number, string] => [1 - position, color]).reverse()
    : stops;
};

const LEADING_NUMBER = /^[−-]?\d*\.?\d+(e[+-]?\d+)?/i;

const parseShown = (text: string): number =>
  Number.parseFloat(text.trim().replace(/^−/, "-").replace(",", "."));

/** Return the scale factor between a displayed number and its stored value. */
const shownFactor = (histogram: ValueHistogram, format: (value: number) => string): number => {
  const reference =
    Math.abs(histogram.max) >= Math.abs(histogram.min) ? histogram.max : histogram.min;
  const shown = parseShown(format(reference).match(LEADING_NUMBER)?.[0] ?? "");
  return reference && Number.isFinite(shown) && shown ? shown / reference : 1;
};

const sameRange = (a: PercentRange, b: PercentRange) =>
  Math.abs(a[0] - b[0]) < 1e-9 && Math.abs(a[1] - b[1]) < 1e-9;

/**
 * A heat-map value histogram with handles that control the color range.
 * Handle positions are percentages of the displayed span.
 */
const ColorRangeHistogram = ({
  plotJson,
  range,
  colorscale,
  logCounts,
  onLogCountsChange,
  onChange,
  onClose,
}: Props) => {
  // React's ids contain characters that url(#...) does not accept.
  const gradientId = `color-range-${useId().replace(/[^\w-]/g, "")}`;
  // Re-binning a large live map should not hold up the plot's own refresh.
  const deferredPlot = useDeferredValue(plotJson) as Parameters<typeof heatmapHistogram>[0];
  const dataRange = useMemo(() => heatmapValueRange(deferredPlot), [deferredPlot]);
  const locked = range.values;

  // Keep the histogram span fixed while a locked handle is being dragged.
  const [frozenSpan, setFrozenSpan] = useState<[number, number] | null>(null);
  const span = dataRange ? (frozenSpan ?? histogramSpan(dataRange, locked)) : null;
  const spanLow = span?.[0];
  const spanHigh = span?.[1];
  const histogram = useMemo(
    () =>
      spanLow === undefined || spanHigh === undefined
        ? null
        : heatmapHistogram(deferredPlot, undefined, [spanLow, spanHigh]),
    [deferredPlot, spanLow, spanHigh],
  );
  const unitMeta = (plotJson.layout as { meta?: { qimchi_units?: { z?: AxisUnitMeta } } })?.meta
    ?.qimchi_units?.z;
  const format = useMemo(
    () => (histogram ? engineeringFormatter(unitMeta, [histogram.min, histogram.max]) : String),
    [histogram, unitMeta],
  );

  const axisRef = useRef<HTMLDivElement | null>(null);
  const [draft, setDraft] = useState<PercentRange | null>(null);
  const [editing, setEditing] = useState<{ end: End; text: string } | null>(null);
  const drag = useRef<{ kind: End | "band"; start: number; from: PercentRange } | null>(null);
  const pending = useRef<PercentRange | null>(null);
  const cancelPreview = useRef<(() => void) | null>(null);
  useEffect(() => () => cancelPreview.current?.(), []);
  const previewDelay = previewDelayMs(histogram?.total ?? 0);

  const stored: PercentRange =
    locked && histogram
      ? [toPercent(histogram, locked[0]), toPercent(histogram, locked[1])]
      : (range.percent ?? FULL_RANGE);
  const [low, high] = draft ?? stored;
  const full: PercentRange =
    locked && histogram && dataRange
      ? [toPercent(histogram, dataRange[0]), toPercent(histogram, dataRange[1])]
      : FULL_RANGE;

  const toRange = (next: PercentRange): ColorRange =>
    locked && histogram
      ? {
          percent: range.percent,
          values: [fromPercent(histogram, next[0]), fromPercent(histogram, next[1])],
        }
      : { percent: isFullRange(next) ? null : next, values: null };

  const commit = (next: PercentRange) => {
    if (!sameRange(next, stored)) onChange(toRange(next), true);
  };

  const preview = (next: PercentRange) => {
    setDraft(next);
    pending.current = next;
    if (cancelPreview.current) return;
    const flush = () => {
      cancelPreview.current = null;
      if (pending.current) onChange(toRange(pending.current), false);
    };
    if (previewDelay) {
      const timer = window.setTimeout(flush, previewDelay);
      cancelPreview.current = () => window.clearTimeout(timer);
    } else {
      const request = requestAnimationFrame(flush);
      cancelPreview.current = () => cancelAnimationFrame(request);
    }
  };

  const toggleLock = () => {
    if (!histogram || !dataRange) return;
    onChange(
      locked
        ? { percent: unlockedRange(dataRange, locked), values: null }
        : {
            percent: range.percent,
            values: [fromPercent(histogram, low), fromPercent(histogram, high)],
          },
      true,
    );
  };

  const percentAt = (clientY: number): number => {
    const rect = axisRef.current?.getBoundingClientRect();
    if (!rect || rect.height <= 0) return 0;
    return Math.min(100, Math.max(0, (1 - (clientY - rect.top) / rect.height) * 100));
  };

  const setEnd = (end: End, percent: number, from: PercentRange): PercentRange =>
    clampRange(end === "low" ? [percent, from[1]] : [from[0], percent], end);

  const onPointerDown = (event: React.PointerEvent<HTMLDivElement>) => {
    if (event.button !== 0 || !histogram || editing) return;
    const handle = (event.target as HTMLElement).closest<HTMLElement>("[data-handle]")?.dataset
      .handle as End | undefined;
    const percent = percentAt(event.clientY);
    let from: PercentRange = [low, high];
    let kind: End | "band";
    setFrozenSpan([histogram.min, histogram.max]);
    if (handle) {
      kind = handle;
    } else if (percent > low && percent < high) {
      kind = "band";
    } else {
      // A click outside the range moves the nearer end there.
      kind = Math.abs(percent - low) <= Math.abs(percent - high) ? "low" : "high";
      from = setEnd(kind, percent, from);
      preview(from);
    }
    drag.current = { kind, start: percent, from };
    event.currentTarget.setPointerCapture(event.pointerId);
  };

  const onPointerMove = (event: React.PointerEvent<HTMLDivElement>) => {
    const current = drag.current;
    if (!current) return;
    const percent = percentAt(event.clientY);
    preview(
      current.kind === "band"
        ? shiftRange(current.from, percent - current.start)
        : setEnd(current.kind, percent, current.from),
    );
  };

  const endDrag = () => {
    if (!drag.current) return;
    cancelPreview.current?.();
    cancelPreview.current = null;
    const next = pending.current;
    drag.current = null;
    pending.current = null;
    setDraft(null);
    setFrozenSpan(null);
    // The preview already changed `range`; save the pending value directly.
    if (next) onChange(toRange(next), true);
  };

  const onHandleKeyDown = (end: End) => (event: React.KeyboardEvent<HTMLDivElement>) => {
    const step = event.shiftKey ? 10 : 1;
    const current = end === "low" ? low : high;
    const target: Record<string, number> = {
      ArrowUp: current + step,
      ArrowRight: current + step,
      ArrowDown: current - step,
      ArrowLeft: current - step,
      PageUp: current + 10,
      PageDown: current - 10,
      Home: 0,
      End: 100,
    };
    if (!(event.key in target)) return;
    event.preventDefault();
    event.stopPropagation();
    commit(setEnd(end, target[event.key], [low, high]));
  };

  const startEditing = (end: End) => {
    if (!histogram) return;
    const shown = format(fromPercent(histogram, end === "low" ? low : high));
    setEditing({ end, text: shown.match(LEADING_NUMBER)?.[0]?.replace(/^−/, "-") ?? "" });
  };

  const finishEditing = (apply: boolean) => {
    if (apply && editing && histogram) {
      const shown = parseShown(editing.text);
      if (Number.isFinite(shown)) {
        const value = shown / shownFactor(histogram, format);
        if (locked) {
          // A locked range may reach beyond the data, so the value is kept as typed.
          const values: [number, number] =
            editing.end === "low"
              ? [Math.min(value, locked[1]), locked[1]]
              : [locked[0], Math.max(value, locked[0])];
          if (values[1] > values[0]) onChange({ percent: range.percent, values }, true);
        } else {
          commit(setEnd(editing.end, toPercent(histogram, value), [low, high]));
        }
      }
    }
    setEditing(null);
  };

  const footerButton =
    "rounded px-1 py-0.5 text-[0.625rem] font-medium text-gray-600 hover:bg-gray-100 qimchi-dark-hover-plain disabled:cursor-not-allowed disabled:opacity-50";

  const endLabel = (end: End) => {
    const percent = end === "low" ? low : high;
    // Place labels outside the range unless they would leave the panel.
    const outward = end === "high" ? percent <= 90 : percent >= 10;
    const above = end === "high" ? outward : !outward;
    const unitText = histogram
      ? format(fromPercent(histogram, percent)).replace(LEADING_NUMBER, "").trim()
      : "";
    const position = above
      ? { bottom: `calc(${percent}% + 4px)` }
      : { top: `calc(${100 - percent}% + 4px)` };
    const name = end === "low" ? "Lower end" : "Upper end";
    return (
      <div className="pointer-events-auto absolute right-0 left-3.5 z-10" style={position}>
        {editing?.end === end ? (
          <span className="flex items-center gap-0.5 rounded bg-white px-0.5 shadow-sm">
            <input
              autoFocus
              aria-label={`Type the ${name.toLowerCase()} of the color range`}
              value={editing.text}
              onChange={(event) => setEditing({ end, text: event.target.value })}
              onKeyDown={(event) => {
                event.stopPropagation();
                if (event.key === "Enter") finishEditing(true);
                if (event.key === "Escape") finishEditing(false);
              }}
              onBlur={() => finishEditing(true)}
              onPointerDown={(event) => event.stopPropagation()}
              className="w-full min-w-0 rounded border border-blue-400 px-0.5 text-[0.625rem] tabular-nums outline-none"
            />
            {unitText && <span className="shrink-0 text-[0.625rem] text-gray-500">{unitText}</span>}
          </span>
        ) : (
          <button
            type="button"
            title={`${name}: click to type a value`}
            onPointerDown={(event) => event.stopPropagation()}
            onDoubleClick={(event) => event.stopPropagation()}
            onClick={() => startEditing(end)}
            className="float-right max-w-full truncate rounded bg-white/85 px-0.5 text-[0.625rem] font-medium tabular-nums text-gray-700 hover:text-blue-600 dark:bg-gray-800/85"
          >
            {histogram ? format(fromPercent(histogram, percent)) : ""}
          </button>
        )}
      </div>
    );
  };

  const handle = (end: End) => {
    const percent = end === "low" ? low : high;
    const name = end === "low" ? "Lower end of the color range" : "Upper end of the color range";
    const line = locked ? "bg-amber-600" : "bg-gray-700";
    const knob = locked ? "border-amber-600" : "border-gray-700";
    return (
      <div
        data-handle={end}
        role="slider"
        tabIndex={0}
        aria-label={name}
        aria-orientation="vertical"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={Math.round(percent * 10) / 10}
        aria-valuetext={histogram ? format(fromPercent(histogram, percent)) : undefined}
        onKeyDown={onHandleKeyDown(end)}
        className="group absolute right-0 left-0 z-20 flex h-3 -translate-y-1/2 cursor-ns-resize items-center outline-none"
        style={{ top: `${100 - percent}%` }}
      >
        <span className={`h-0.5 flex-1 ${line} group-focus-visible:bg-blue-600`} />
        <span
          className={`h-2.5 w-2.5 shrink-0 rounded-full border-2 ${knob} bg-white group-hover:border-blue-600 group-focus-visible:border-blue-600`}
        />
      </div>
    );
  };

  const bins = histogram?.counts.length ?? 0;
  const bars = useMemo(() => {
    if (!histogram) return [];
    const { counts } = histogram;
    const peak = counts.reduce((max, count) => Math.max(max, count), 0);
    const scale = (count: number) =>
      logCounts ? Math.log1p(count) / Math.log1p(peak) : count / peak;
    return Array.from(counts, (count, bin) => ({
      bin,
      count,
      width: count && peak ? Math.max(0.6, scale(count) * (100 - BAR_START)) : 0,
    }));
  }, [histogram, logCounts]);
  const binTitle = (bin: number, count: number) =>
    histogram
      ? `${format(histogram.min + ((histogram.max - histogram.min) * bin) / bins)} to ${format(
          histogram.min + ((histogram.max - histogram.min) * (bin + 1)) / bins,
        )}: ${count.toLocaleString()} ${count === 1 ? "point" : "points"}`
      : "";

  const stops = colorStops(colorscale);
  const inRange = (bin: number) => {
    const centre = ((bin + 0.5) / bins) * 100;
    return centre >= low && centre <= high;
  };

  return (
    <div
      role="group"
      aria-label="Color range histogram"
      className="flex w-28 shrink-0 flex-col self-stretch border-l border-gray-200 bg-white py-1.5 pr-1.5 pl-1 font-sans select-none"
    >
      <div className="mb-1 flex items-center gap-0.5 pl-0.5">
        <span className="min-w-0 flex-1 truncate text-[0.6875rem] font-medium text-gray-700">
          Color range
        </span>
        <Tooltip
          content={
            locked
              ? "Unlock and follow the data range"
              : "Lock these values while the data range changes"
          }
          position="left"
        >
          <button
            type="button"
            onClick={toggleLock}
            disabled={!histogram}
            aria-label="Lock color range values"
            aria-pressed={Boolean(locked)}
            className={`rounded p-0.5 disabled:opacity-50 ${
              locked
                ? "bg-amber-100 text-amber-700"
                : "qimchi-dark-hover-plain text-gray-500 hover:bg-gray-100"
            }`}
          >
            {locked ? <Lock size={12} /> : <LockOpen size={12} />}
          </button>
        </Tooltip>
        <Tooltip content="Close the histogram (Z)" position="left">
          <button
            type="button"
            onClick={onClose}
            aria-label="Close color histogram"
            className="qimchi-dark-hover-plain rounded p-0.5 text-gray-500 hover:bg-gray-100"
          >
            <X size={12} />
          </button>
        </Tooltip>
      </div>

      {histogram && histogram.max > histogram.min ? (
        <div
          ref={axisRef}
          className="relative my-2 min-h-0 flex-1 cursor-pointer touch-none"
          onPointerDown={onPointerDown}
          onPointerMove={onPointerMove}
          onPointerUp={endDrag}
          onPointerCancel={endDrag}
          onDoubleClick={() => commit(full)}
          title="Drag the handles or the band between them. Double-click to show the whole range."
        >
          <svg
            className="absolute inset-0 h-full w-full"
            viewBox={`0 0 100 ${bins}`}
            preserveAspectRatio="none"
            aria-hidden
          >
            <defs>
              <linearGradient
                id={gradientId}
                gradientUnits="userSpaceOnUse"
                x1="0"
                x2="0"
                y1={bins * (1 - low / 100)}
                y2={bins * (1 - high / 100)}
              >
                {stops.map(([position, color], index) => (
                  <stop key={index} offset={position} stopColor={color} />
                ))}
              </linearGradient>
            </defs>
            <rect x="0" y="0" width="10" height={bins} fill={`url(#${gradientId})`} />
            <g className="text-gray-300" fill="currentColor">
              {bars.map(({ bin, count, width }) =>
                width && !inRange(bin) ? (
                  <rect key={bin} x={BAR_START} y={bins - 1 - bin} width={width} height={0.85}>
                    <title>{binTitle(bin, count)}</title>
                  </rect>
                ) : null,
              )}
            </g>
            <g fill={`url(#${gradientId})`}>
              {bars.map(({ bin, count, width }) =>
                width && inRange(bin) ? (
                  <rect key={bin} x={BAR_START} y={bins - 1 - bin} width={width} height={0.85}>
                    <title>{binTitle(bin, count)}</title>
                  </rect>
                ) : null,
              )}
            </g>
          </svg>
          <div
            className="absolute right-0 left-0 cursor-grab bg-blue-500/5 active:cursor-grabbing"
            style={{ top: `${100 - high}%`, bottom: `${low}%` }}
            aria-hidden
          />
          {handle("high")}
          {handle("low")}
          {endLabel("high")}
          {endLabel("low")}
        </div>
      ) : (
        <p className="my-2 flex-1 px-0.5 text-[0.625rem] leading-snug text-gray-500">
          {histogram
            ? "Every point has the same value, so there is no range to set."
            : "No values to show yet."}
        </p>
      )}

      <div className="flex items-center justify-between gap-0.5">
        <Tooltip content="Show the whole range (double-click the histogram)" position="left">
          <button
            type="button"
            className={footerButton}
            disabled={!histogram || sameRange([low, high], full)}
            onClick={() => commit(full)}
          >
            Full
          </button>
        </Tooltip>
        <Tooltip content="Leave out the lowest and highest 1% of points" position="left">
          <button
            type="button"
            className={footerButton}
            disabled={!histogram || histogram.max <= histogram.min}
            onClick={() => histogram && commit(clipOutliers(histogram))}
          >
            Clip
          </button>
        </Tooltip>
        <Tooltip content="Count the points on a log scale" position="left">
          <button
            type="button"
            aria-pressed={logCounts}
            className={`${footerButton} ${logCounts ? "bg-blue-100 text-blue-700" : ""}`}
            onClick={() => onLogCountsChange(!logCounts)}
          >
            Log
          </button>
        </Tooltip>
      </div>
    </div>
  );
};

export default ColorRangeHistogram;
