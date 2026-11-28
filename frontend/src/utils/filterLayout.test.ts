import { describe, expect, it } from "vitest";

import { filterLayout, hiddenToStore, orderToStore } from "./filterLayout";

const builtIn = ["diff", "savgol", "sma", "fft"];

describe("filterLayout", () => {
  it("keeps the built-in order when nothing is saved", () => {
    const layout = filterLayout(builtIn, { order: [], hidden: [] });
    expect(layout.order).toEqual(builtIn);
    expect([...layout.hidden]).toEqual([]);
  });

  it("appends filters missing from the saved order and ignores unknown filters", () => {
    const layout = filterLayout(builtIn, {
      order: ["fft", "gone", "diff"],
      hidden: ["sma", "gone"],
    });
    expect(layout.order).toEqual(["fft", "diff", "savgol", "sma"]);
    expect([...layout.hidden]).toEqual(["sma"]);
  });
});

describe("saving the layout", () => {
  it("saves no order while it is the built-in one", () => {
    expect(orderToStore(builtIn, [...builtIn])).toEqual([]);
    expect(orderToStore(builtIn, ["sma", "diff", "savgol", "fft"])).toEqual([
      "sma",
      "diff",
      "savgol",
      "fft",
    ]);
  });

  it("hides and shows one filter, leaving the rest alone", () => {
    const prefs = { order: [], hidden: ["fft"] };
    expect(hiddenToStore(prefs, "sma", true)).toEqual(["fft", "sma"]);
    expect(hiddenToStore(prefs, "fft", false)).toEqual([]);
    expect(hiddenToStore(prefs, "fft", true)).toEqual(["fft"]);
  });
});
