import { create } from "zustand";

/** The two panels shared by all plots in the Viewer. */
export type PlotPanelKind = "appearance" | "filters";
export const PLOT_PANEL_KINDS: PlotPanelKind[] = ["appearance", "filters"];

export interface PanelPlot {
  id: string;
  label: string;
  /** The measurement's title. */
  title: string;
  type: "heatmap" | "line";
}

interface PlotPanelState {
  /** The plot shown by each open panel. */
  open: Record<PlotPanelKind, string | null>;
  /** Last location of each panel, to ensure switching plots keeps it in place. */
  positions: Record<PlotPanelKind, { x: number; y: number } | null>;
  /** The tab shown by each panel; it stays when the panel switches plots. */
  tabs: Record<PlotPanelKind, string | null>;
  /** Panels waiting to reopen after their plot was closed. */
  orphaned: Record<PlotPanelKind, boolean>;
  plots: Record<string, PanelPlot>;
  openPanel: (kind: PlotPanelKind, plotId: string) => void;
  /** Close the panel, but only if it is still showing `plotId`. */
  closePanel: (kind: PlotPanelKind, plotId?: string) => void;
  closeAll: () => void;
  setPosition: (kind: PlotPanelKind, position: { x: number; y: number }) => void;
  setTab: (kind: PlotPanelKind, tab: string) => void;
  registerPlot: (plot: PanelPlot) => void;
  unregisterPlot: (plotId: string) => void;
}

export const usePlotPanelStore = create<PlotPanelState>()((set) => ({
  open: { appearance: null, filters: null },
  positions: { appearance: null, filters: null },
  tabs: { appearance: null, filters: null },
  orphaned: { appearance: false, filters: false },
  plots: {},
  openPanel: (kind, plotId) =>
    set((state) => ({
      open: { ...state.open, [kind]: plotId },
      orphaned: { ...state.orphaned, [kind]: false },
    })),
  closePanel: (kind, plotId) =>
    set((state) =>
      plotId === undefined || state.open[kind] === plotId
        ? {
            open: { ...state.open, [kind]: null },
            orphaned: { ...state.orphaned, [kind]: false },
          }
        : state,
    ),
  closeAll: () =>
    set({
      open: { appearance: null, filters: null },
      orphaned: { appearance: false, filters: false },
    }),
  setPosition: (kind, position) =>
    set((state) => ({ positions: { ...state.positions, [kind]: position } })),
  setTab: (kind, tab) => set((state) => ({ tabs: { ...state.tabs, [kind]: tab } })),
  registerPlot: (plot) =>
    set((state) => {
      const current = state.plots[plot.id];
      if (
        current &&
        current.label === plot.label &&
        current.title === plot.title &&
        current.type === plot.type
      ) {
        return state;
      }
      return { plots: { ...state.plots, [plot.id]: plot } };
    }),
  unregisterPlot: (plotId) =>
    set((state) => {
      if (!(plotId in state.plots)) return state;
      const plots = { ...state.plots };
      delete plots[plotId];
      const open = { ...state.open };
      const orphaned = { ...state.orphaned };
      for (const kind of PLOT_PANEL_KINDS) {
        if (open[kind] === plotId) {
          open[kind] = null;
          orphaned[kind] = true;
        }
      }
      return { plots, open, orphaned };
    }),
}));

/** Return registered plots in their current Viewer order. */
export function plotsInViewerOrder(plots: Record<string, PanelPlot>): PanelPlot[] {
  const position = (id: string) => {
    const node = document.querySelector(`[data-plot-id="${CSS.escape(id)}"]`);
    return node ? Array.from(document.querySelectorAll("[data-plot-id]")).indexOf(node) : -1;
  };
  return Object.values(plots).sort((a, b) => position(a.id) - position(b.id));
}
