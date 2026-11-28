import { useEffect, useId, useRef, useState } from "react";
import { ChartLine, Check, ChevronDown, Grid, GripVertical } from "lucide-react";

import {
  plotsInViewerOrder,
  usePlotPanelStore,
  type PlotPanelKind,
} from "../../stores/plotPanelStore";
import { formatTitleWithUUID } from "./UtilComponents";

/** Class applied to panel-header controls that must not start a drag. */
export const PANEL_NO_DRAG = "panel-no-drag";

const typeIcon = (type: string, size: number) =>
  type === "heatmap" ? (
    <Grid size={size} className="shrink-0 text-purple-600" aria-hidden />
  ) : (
    <ChartLine size={size} className="shrink-0 text-blue-600" aria-hidden />
  );

/**
 * Render a shared panel header with a drag handle, plot type, and optional plot picker.
 */
const PanelPlotPicker = ({
  kind,
  plotId,
  plotType,
  title,
}: {
  kind: PlotPanelKind;
  plotId?: string;
  plotType: string;
  title: string;
}) => {
  const plots = usePlotPanelStore((state) => state.plots);
  // Read the DOM order each time because plots can be rearranged.
  const ordered = plotsInViewerOrder(plots);
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const rootRef = useRef<HTMLDivElement | null>(null);
  const listId = useId();

  const current = ordered.findIndex((plot) => plot.id === plotId);
  const selected = current >= 0 ? ordered[current] : undefined;
  const panelName = kind === "appearance" ? "Appearance" : "Filters";

  useEffect(() => {
    if (!open) return;
    const closeOutside = (event: PointerEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("pointerdown", closeOutside);
    return () => document.removeEventListener("pointerdown", closeOutside);
  }, [open]);

  const show = () => {
    setActive(Math.max(0, current));
    setOpen(true);
  };

  const choose = (index: number) => {
    const plot = ordered[index];
    if (plot) usePlotPanelStore.getState().openPanel(kind, plot.id);
    setOpen(false);
  };

  const onKeyDown = (event: React.KeyboardEvent) => {
    const keys: Record<string, () => void> = {
      ArrowDown: () => (open ? setActive((i) => Math.min(ordered.length - 1, i + 1)) : show()),
      ArrowUp: () => (open ? setActive((i) => Math.max(0, i - 1)) : show()),
      Home: () => setActive(0),
      End: () => setActive(ordered.length - 1),
      Enter: () => (open ? choose(active) : show()),
      " ": () => (open ? choose(active) : show()),
      Escape: () => setOpen(false),
    };
    if (!keys[event.key] || (event.key === "Escape" && !open)) return;
    event.preventDefault();
    // Keep Escape and panel shortcuts from also firing while the list is open.
    event.stopPropagation();
    keys[event.key]();
  };

  return (
    <div className="flex min-w-0 flex-1 items-center gap-1.5">
      <GripVertical size={16} className="shrink-0 text-gray-400" aria-hidden />
      {typeIcon(plotType, 18)}
      {ordered.length < 2 || !selected ? (
        <h2 className="min-w-0 truncate text-base font-semibold text-gray-800">
          {formatTitleWithUUID(title || "Plot", 25)}
        </h2>
      ) : (
        <div ref={rootRef} className={`${PANEL_NO_DRAG} relative min-w-0 flex-1`}>
          <button
            type="button"
            aria-label={`Plot shown in the ${panelName} panel`}
            aria-haspopup="listbox"
            aria-expanded={open}
            aria-controls={open ? listId : undefined}
            aria-activedescendant={open ? `${listId}-${active}` : undefined}
            title={`${selected.label} · ${selected.title}`}
            onClick={() => (open ? setOpen(false) : show())}
            onKeyDown={onKeyDown}
            className="qimchi-dark-hover-plain flex w-full min-w-0 cursor-pointer items-center gap-1 rounded-md px-1.5 py-0.5 text-left hover:bg-gray-300/70 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-400"
          >
            <span className="flex min-w-0 flex-1 flex-col leading-tight">
              <span className="truncate text-sm font-semibold text-gray-800">
                {current + 1}. {selected.label}
              </span>
              <span className="truncate text-[0.6875rem] text-gray-500">{selected.title}</span>
            </span>
            <ChevronDown
              size={16}
              className={`shrink-0 text-gray-500 transition-transform ${open ? "rotate-180" : ""}`}
              aria-hidden
            />
          </button>
          {open && (
            <ul
              id={listId}
              role="listbox"
              aria-label={`Plots for the ${panelName} panel`}
              className="absolute left-0 right-0 top-full z-50 mt-1 max-h-72 overflow-auto rounded-md border border-gray-300 bg-white py-1 shadow-lg"
            >
              {ordered.map((plot, index) => (
                <li
                  key={plot.id}
                  id={`${listId}-${index}`}
                  role="option"
                  aria-selected={index === current}
                  onPointerEnter={() => setActive(index)}
                  onClick={(event) => {
                    // The containing plot handles clicks too; stop it from selecting itself first.
                    event.stopPropagation();
                    choose(index);
                  }}
                  className={`flex cursor-pointer items-center gap-2 px-2 py-1 ${
                    index === active ? "bg-blue-50" : ""
                  }`}
                >
                  <span className="w-4 shrink-0 text-right text-xs tabular-nums text-gray-500">
                    {index + 1}
                  </span>
                  {typeIcon(plot.type, 14)}
                  <span className="flex min-w-0 flex-1 flex-col leading-tight">
                    <span className="truncate text-sm text-gray-800">{plot.label}</span>
                    <span className="truncate text-[0.6875rem] text-gray-500">{plot.title}</span>
                  </span>
                  {index === current && <Check size={14} className="shrink-0 text-blue-600" />}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
};

export default PanelPlotPicker;
