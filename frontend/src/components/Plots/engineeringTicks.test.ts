import { describe, expect, it } from "vitest";

import {
  engineeringPresentation,
  minorDivisions,
  minorTickValues,
  unitMetaFromLayout,
} from "./engineeringTicks";

const microamps = {
  unit: "A",
  engineering_scale: 1,
  engineering_titles: {
    "0": "Current (A)",
    "-3": "Current (mA)",
    "-6": "Current (µA)",
    "-9": "Current (nA)",
  },
};

describe("engineeringPresentation", () => {
  it("ticks a full sweep in the prefix that suits it", () => {
    const result = engineeringPresentation(microamps, [-1e-4, 1e-4], 5);

    expect(result?.title).toBe("Current (µA)");
    expect(result?.ticktext).toEqual(["−100", "−50", "0", "50", "100"]);
  });

  it("re-ticks for a zoomed-in range", () => {
    const result = engineeringPresentation(microamps, [-1.2e-5, 1.1e-5], 5);

    expect(result?.ticktext).toEqual(["−10", "−5", "0", "5", "10"]);
    expect(result?.tickvals).toEqual([-1e-5, -5e-6, 0, 5e-6, 1e-5]);
  });

  it("moves to a smaller prefix when the zoom goes deep enough", () => {
    const result = engineeringPresentation(microamps, [-2e-9, 2e-9], 5);

    expect(result?.title).toBe("Current (nA)");
  });

  it("returns no presentation for an axis without unit information", () => {
    expect(engineeringPresentation(undefined, [0, 1], 5)).toBeNull();
    expect(engineeringPresentation({ unit: "A" }, [0, 1], 5)).toBeNull();
  });

  it("puts the prefix on the labels when there is no unit to carry it", () => {
    // A filter can cancel the units; the magnitude still has to read sensibly.
    const result = engineeringPresentation({ unit: "", engineering_scale: 1 }, [0, 0.001], 5);

    expect(result?.title).toBeUndefined();
    expect(result?.ticktext.some((text) => text.endsWith("m"))).toBe(true);
  });
});

describe("engineeringPresentation with a unit that cannot take a prefix", () => {
  const title = "$\\mathrm{intensity}\\;\\left(\\frac{\\mathrm{V}^{2}}{\\mathrm{Hz}}\\right)$";
  const spectral = { unit: "V^2/Hz", engineering_scale: 1, engineering_titles: { "0": title } };

  it("puts the power of ten in the title so tiny values do not all read 0", () => {
    const result = engineeringPresentation(spectral, [0, 6e-9], 5);

    expect(result?.title).toContain("\\left(10^{-9}\\,");
    expect(result?.ticktext.filter((text) => text === "0")).toHaveLength(1);
  });

  it("leaves the title alone when no power is needed", () => {
    expect(engineeringPresentation(spectral, [0, 6], 5)?.title).toBe(title);
  });
});

describe("engineeringPresentation with a fixed step", () => {
  it("puts a tick at every step from the start, in data units", () => {
    const result = engineeringPresentation(microamps, [-1e-4, 1e-4], 5, {
      step: 4e-5,
      start: 2e-5,
    });

    expect(result?.ticktext).toEqual(["−100", "−60", "−20", "20", "60", "100"]);
  });

  it("falls back to automatic ticks for an unusable or excessive step", () => {
    const automatic = engineeringPresentation(microamps, [-1e-4, 1e-4], 5);
    for (const step of [0, -1, null, 1e-9]) {
      expect(engineeringPresentation(microamps, [-1e-4, 1e-4], 5, { step })).toEqual(automatic);
    }
  });
});

describe("minor ticks", () => {
  it("divides each major step and stays inside the data", () => {
    expect(minorTickValues([0, 10, 20], [-4, 23], 5)).toEqual([
      -4, -2, 2, 4, 6, 8, 12, 14, 16, 18, 22,
    ]);
  });

  it("returns no minor ticks without two majors or two divisions", () => {
    expect(minorTickValues([0], [0, 10], 5)).toEqual([]);
    expect(minorTickValues([0, 10], [0, 10], 1)).toEqual([]);
  });

  it("reads the divisions Appearance stores on an axis", () => {
    expect(minorDivisions({ nticks: 5, minor: { nticks: 25 } })).toBe(5);
    expect(minorDivisions({ nticks: 5, minor: { nticks: 2 } })).toBe(1);
    expect(minorDivisions(undefined)).toBe(1);
    expect(minorDivisions({ nticks: 1, minor: { nticks: 100000 } })).toBe(20);
    expect(minorDivisions({ nticks: 5, minor: { nticks: "many" } })).toBe(1);
  });
});

describe("unitMetaFromLayout", () => {
  it("reads the axis units the backend attached", () => {
    expect(unitMetaFromLayout({ meta: { qimchi_units: { x: microamps } } }).x).toBe(microamps);
    expect(unitMetaFromLayout({})).toEqual({});
    expect(unitMetaFromLayout(undefined)).toEqual({});
  });
});
