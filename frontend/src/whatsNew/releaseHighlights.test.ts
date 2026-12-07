import { describe, expect, it } from "vitest";

import { compareReleases, releaseOf, shouldShowHighlights } from "./releaseHighlights";

describe("releaseOf", () => {
  it("removes a leading v and any pre-release suffix", () => {
    expect(releaseOf("v0.7.3-rc.3")).toBe("0.7.3");
    expect(releaseOf("0.7.3")).toBe("0.7.3");
  });
});

describe("compareReleases", () => {
  it("compares numeric version parts", () => {
    expect(compareReleases("0.7.10", "0.7.9")).toBeGreaterThan(0);
    expect(compareReleases("0.7.2", "0.7.3-rc.1")).toBeLessThan(0);
    expect(compareReleases("0.7.3-rc.1", "0.7.3")).toBe(0);
  });
});

describe("shouldShowHighlights", () => {
  it("shows unseen highlights after an upgrade", () => {
    expect(shouldShowHighlights("0.7.4", "", true)).toBe(true);
    expect(shouldShowHighlights("0.7.4-rc.1", "0.7.2", true)).toBe(true);
    expect(shouldShowHighlights("0.7.4", "0.7.4", true)).toBe(false);
  });

  it("shows the 0.7.4 highlights to users who already saw those of 0.7.3", () => {
    expect(shouldShowHighlights("0.7.4", "0.7.3", true)).toBe(true);
  });

  it("does not interrupt the first-launch walkthrough", () => {
    expect(shouldShowHighlights("0.7.4", "", false)).toBe(false);
  });

  it("shows nothing when highlights are unavailable or the version is older", () => {
    expect(shouldShowHighlights("0.7.5", "0.7.4", true)).toBe(false);
    expect(shouldShowHighlights("0.7.4", "0.8.0", true)).toBe(false);
  });
});
