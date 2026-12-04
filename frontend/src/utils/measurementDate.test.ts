import { describe, expect, it } from "vitest";

import { DATE_FORMATS, formatMeasurementDate, measurementStart } from "./measurementDate";
import { normalizeHexColor, tagIconColor } from "./tagColors";

describe("formatMeasurementDate", () => {
  const qanary = "2025-04-09T19:25:34.311282";

  it("formats the time as written in the file", () => {
    expect(DATE_FORMATS.map((format) => formatMeasurementDate(qanary, format))).toEqual([
      "09-04-2025 19:25:34",
      "2025-04-09 19:25:34",
      "09/04/2025 19:25:34",
      "04/09/2025 19:25:34",
      "9 Apr 2025, 19:25",
      "09-04-2025",
    ]);
  });

  it("preserves the measurement's time zone", () => {
    expect(formatMeasurementDate("2026-09-11 10:00:00+0530", "YYYY-MM-DD HH:mm:ss")).toBe(
      "2026-09-11 10:00:00",
    );
  });

  it("reads the Unix timestamps stored by QCoDeS", () => {
    expect(formatMeasurementDate(0, "DD-MM-YYYY")).toMatch(/^(31-12-1969|01-01-1970)$/);
  });

  it("can omit seconds", () => {
    expect(formatMeasurementDate(qanary, "DD-MM-YYYY HH:mm:ss", { seconds: false })).toBe(
      "09-04-2025 19:25",
    );
  });

  it("returns null for missing or invalid dates", () => {
    expect(formatMeasurementDate("N/A", "DD-MM-YYYY")).toBeNull();
    expect(formatMeasurementDate(undefined, "DD-MM-YYYY")).toBeNull();
  });
});

describe("measurementStart", () => {
  it("prefers Qanary's Timestamp and ignores missing values", () => {
    expect(measurementStart({ Timestamp: "N/A", run_timestamp: "2026-01-02" })).toBe("2026-01-02");
    expect(measurementStart({ Timestamp: "2025-01-01" })).toBe("2025-01-01");
    expect(measurementStart(undefined)).toBeUndefined();
  });
});

describe("tagIconColor", () => {
  const tags = [
    { id: 1, color: "#ef4444" },
    { id: 2, color: null },
  ];

  it("uses the custom color of a measurement's only tag", () => {
    expect(tagIconColor([1], tags)).toBe("#ef4444");
  });

  it("uses the default for zero, multiple, or uncolored tags", () => {
    expect(tagIconColor([], tags)).toBeUndefined();
    expect(tagIconColor([1, 2], tags)).toBeUndefined();
    expect(tagIconColor([2], tags)).toBeUndefined();
  });
});

describe("normalizeHexColor", () => {
  it("accepts six or three hex digits, with or without #", () => {
    expect(normalizeHexColor("#3B82F6")).toBe("#3b82f6");
    expect(normalizeHexColor("3b82f6")).toBe("#3b82f6");
    expect(normalizeHexColor("#f80")).toBe("#ff8800");
  });

  it("rejects invalid colors", () => {
    expect(normalizeHexColor("#12345")).toBeNull();
    expect(normalizeHexColor("blue")).toBeNull();
    expect(normalizeHexColor("")).toBeNull();
  });
});
