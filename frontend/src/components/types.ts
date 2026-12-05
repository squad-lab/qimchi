/**
 * Centralized shared exported types (non-interface)
 **/

export type PlotAppearanceSettings = {
  hmap?: {
    colorscale: string;
    rangecolor?: [number, number] | null;
    /** Absolute color-range values used while the range is locked. */
    rangevalues?: [number, number] | null;
  };
  line: {
    mode: string;
    color: string;
    width: number;
    opacity: number;
    dash: string;
    shape: string;
    smoothing: number;
  };
  marker: {
    color: string;
    size: number;
    symbol: string;
    opacity: number;
  };
  x: {
    maj: {
      showgrid: boolean;
      type: string;
      nticks: number;
      gridcolor: string;
      griddash: string;
      gridwidth: number;
      tickcolor: string;
      tickwidth: number;
      ticklen: number;
      tickangle: number;
      /** A fixed step between major ticks, in the axis's data units; null for automatic. */
      dtick: number | null;
      /** Fixed ticks start counting from here; null for zero. */
      tick0: number | null;
    };
    min: {
      showgrid: boolean;
      showticks: boolean;
      /** Minor divisions in each major step. */
      nticks: number;
      gridcolor: string;
      griddash: string;
      gridwidth: number;
      tickcolor: string;
      tickwidth: number;
      ticklen: number;
    };
  };
  y: {
    maj: {
      showgrid: boolean;
      type: string;
      nticks: number;
      gridcolor: string;
      griddash: string;
      gridwidth: number;
      tickcolor: string;
      tickwidth: number;
      ticklen: number;
      tickangle: number;
      /** A fixed step between major ticks, in the axis's data units; null for automatic. */
      dtick: number | null;
      /** Fixed ticks start counting from here; null for zero. */
      tick0: number | null;
    };
    min: {
      showgrid: boolean;
      showticks: boolean;
      /** Minor divisions in each major step. */
      nticks: number;
      gridcolor: string;
      griddash: string;
      gridwidth: number;
      tickcolor: string;
      tickwidth: number;
      ticklen: number;
    };
  };
};
