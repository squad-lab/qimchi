import { describe, expect, it } from "vitest";
import { explorerTimeTooltip, formatExplorerTime, localUtcOffset } from "./explorerTime";

describe("explorer times", () => {
  const started = new Date("2026-03-28T23:30:00Z");

  it("shows UTC regardless of the computer's time zone", () => {
    expect(formatExplorerTime(started, "utc")).toBe("2026-03-28 23:30");
  });

  it("shows local time in the computer's time zone", () => {
    const local = new Date(2026, 2, 29, 0, 30);
    expect(formatExplorerTime(local, "local")).toBe("2026-03-29 00:30");
  });

  it("can show seconds", () => {
    expect(formatExplorerTime(new Date("2026-03-28T23:30:07Z"), "utc", true)).toBe(
      "2026-03-28 23:30:07",
    );
  });

  it("shows nothing for a missing or invalid time", () => {
    expect(formatExplorerTime(undefined, "utc")).toBe("");
    expect(formatExplorerTime(new Date("not a date"), "local")).toBe("");
    expect(explorerTimeTooltip(undefined)).toBeUndefined();
  });

  it("names the local offset from UTC", () => {
    expect(localUtcOffset(started)).toMatch(/^UTC[+−]\d\d:\d\d$/);
  });

  it("gives both readings in the tooltip", () => {
    const tooltip = explorerTimeTooltip(started) ?? "";
    expect(tooltip.split("\n")[0]).toBe("2026-03-28 23:30:00 UTC");
    expect(tooltip).toContain("local time (UTC");
  });
});
