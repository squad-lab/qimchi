import { beforeEach, describe, expect, it } from "vitest";

import { plotsInViewerOrder, usePlotPanelStore } from "./plotPanelStore";

const plot = (id: string) => ({ id, label: id, title: `Run ${id}`, type: "line" as const });
const store = () => usePlotPanelStore.getState();

beforeEach(() => {
  usePlotPanelStore.setState({
    open: { appearance: null, filters: null },
    positions: { appearance: null, filters: null },
    tabs: { appearance: null, filters: null },
    orphaned: { appearance: false, filters: false },
    plots: {},
  });
  document.body.innerHTML = "";
});

describe("plotPanelStore", () => {
  it("shows one plot per panel and moves the panel when another plot opens it", () => {
    store().openPanel("filters", "a");
    store().openPanel("filters", "b");

    expect(store().open).toEqual({ appearance: null, filters: "b" });
  });

  it("closes a panel only when it still shows the requesting plot", () => {
    store().openPanel("appearance", "a");
    store().closePanel("appearance", "b");
    expect(store().open.appearance).toBe("a");

    store().closePanel("appearance", "a");
    expect(store().open.appearance).toBeNull();
  });

  it("keeps the tab and position when the panel switches plots", () => {
    store().openPanel("filters", "a");
    store().setTab("filters", "Normalize");
    store().setPosition("filters", { x: 10, y: 20 });
    store().openPanel("filters", "b");

    expect(store().tabs.filters).toBe("Normalize");
    expect(store().positions.filters).toEqual({ x: 10, y: 20 });
  });

  it("marks a panel as orphaned when its plot closes, until the panel reopens", () => {
    store().registerPlot(plot("a"));
    store().openPanel("filters", "a");
    store().unregisterPlot("a");

    expect(store().open.filters).toBeNull();
    expect(store().orphaned).toEqual({ appearance: false, filters: true });

    store().openPanel("filters", "b");
    expect(store().orphaned.filters).toBe(false);
  });

  it("closes both panels and clears orphaned state with closeAll", () => {
    store().openPanel("filters", "a");
    store().openPanel("appearance", "a");
    usePlotPanelStore.setState({ orphaned: { appearance: true, filters: false } });
    store().closeAll();

    expect(store().open).toEqual({ appearance: null, filters: null });
    expect(store().orphaned).toEqual({ appearance: false, filters: false });
  });

  it("keeps the same plots object when a plot registers unchanged", () => {
    store().registerPlot(plot("a"));
    const before = store().plots;
    store().registerPlot(plot("a"));
    expect(store().plots).toBe(before);

    store().registerPlot({ ...plot("a"), title: "Renamed" });
    expect(store().plots.a.title).toBe("Renamed");
  });

  it("orders plots as the Viewer shows them", () => {
    document.body.innerHTML = '<div data-plot-id="b"></div><div data-plot-id="a"></div>';

    expect(plotsInViewerOrder({ a: plot("a"), b: plot("b") }).map((p) => p.id)).toEqual(["b", "a"]);
  });
});
