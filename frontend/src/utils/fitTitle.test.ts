import { describe, expect, it } from "vitest";

import { fitColorbarTitleToWidth, fitTitleToWidth } from "./fitTitle";

// jsdom has no canvas, so text is measured as 0.55 em per character: 8.8 px at 16 px.
const layout = (text: string) => ({
  title: { text, font: { size: 16 } },
  margin: { t: 40 },
});

describe("fitTitleToWidth", () => {
  it("keeps a title on one line when it fits", () => {
    const short = layout("Bias sweep");
    expect(fitTitleToWidth(short, 600)).toBe(short);
  });

  it("wraps a long title onto two lines and makes room for the second", () => {
    const title = "Bias Current Sweep: 11-4abfc5a1* (Josephson Junction IHPCVD11_026_2_B3)";
    const fitted = fitTitleToWidth(layout(title), 500);

    const lines = (fitted.title as { text: string }).text.split("<br>");
    expect(lines).toHaveLength(2);
    expect(lines.join(" ")).toBe(title);
    expect(fitted.margin.t).toBe(72);
    expect((fitted.title as unknown as { pad: { t: number } }).pad.t).toBe(11);
  });

  it("shortens a line in the middle when even two lines are too narrow", () => {
    const fitted = fitTitleToWidth(layout("Abcdefghijklmnopqrstuvwxyz0123456789 second"), 250);

    const [first] = (fitted.title as { text: string }).text.split("<br>");
    expect(first).toMatch(/^Abc.*….*789$/);
    // 250 px wide less 44 px on each side leaves room for 18 characters.
    expect(first.length).toBeLessThanOrEqual(18);
  });

  it("does not alter titles containing markup or TeX", () => {
    const tex = layout("$\frac{dI}{dV}$ over a very long sweep of the gate voltage");
    expect(fitTitleToWidth(tex, 200)).toBe(tex);
  });
});

describe("fitColorbarTitleToWidth", () => {
  const heatmap = (text: string) => ({
    margin: { l: 50, r: 120, t: 40, b: 50 },
    annotations: [
      { name: "other", text: "kept as it is" },
      { name: "qimchi-colorbar-title", text, x: 1.02, font: { size: 16 } },
    ],
  });

  it("keeps a color-bar title on one line when it fits", () => {
    const short = heatmap("I (nA)");
    expect(fitColorbarTitleToWidth(short, 600)).toBe(short);
  });

  it("wraps a long title at its spaces", () => {
    // 120 px of margin, less 2% of a 430 px plot and 6 px, leaves 105 px: 11 characters.
    const fitted = fitColorbarTitleToWidth(heatmap("Device Current (nA)"), 600);

    expect(fitted.annotations[1].text).toBe("Device<br>Current<br>(nA)");
    expect(fitted.annotations[0].text).toBe("kept as it is");
  });

  it("wraps backend TeX titles between words without splitting the unit", () => {
    const title = "$\\mathrm{Device\\ Current}\\;\\left(\\mathrm{nA}\\right)$";
    const fitted = fitColorbarTitleToWidth(heatmap(title), 600);

    expect(fitted.annotations[1].text).toBe(
      "$\\begin{aligned}&\\mathrm{Device}\\\\&\\mathrm{Current}\\\\&\\left(\\mathrm{nA}\\right)\\end{aligned}$",
    );
  });

  it("keeps a fitting TeX title on one line", () => {
    const short = heatmap("$\\mathrm{I}\\;\\left(\\mathrm{nA}\\right)$");
    expect(fitColorbarTitleToWidth(short, 600)).toBe(short);
  });

  it("does not alter unsupported TeX color-bar titles", () => {
    const tex = heatmap("$I_{\\mathrm{device}}$ through the junction (nA)");
    expect(fitColorbarTitleToWidth(tex, 600)).toBe(tex);
  });
});
