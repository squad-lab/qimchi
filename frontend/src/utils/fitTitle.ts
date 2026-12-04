/**
 * Fit plot and color bar titles to the rendered width. Plot titles use at most
 * two lines; color bar titles may use more. Lines that still do not fit are
 * shortened in the middle. Screen and export layouts use the same fitting.
 */
import type { Layout } from "plotly.js";

// Room kept clear on each side of the title, for the status badge.
const SIDE_ROOM_PX = 44;
// Extra top margin for the title's second line.
const LINE_HEIGHT_EM = 1.3;
// Plotly lifts a two-line title by most of a line; this moves it back down.
const SECOND_LINE_LIFT_EM = 0.7;
const DEFAULT_FONT = { family: "Fira Sans, Arial, sans-serif", size: 16 };

let context: CanvasRenderingContext2D | null | undefined;

/** Measure rendered text width in pixels. */
const textWidth = (text: string, size: number, family: string): number => {
  if (context === undefined) {
    try {
      context = document.createElement("canvas").getContext("2d");
    } catch {
      context = null;
    }
  }
  if (!context) return text.length * size * 0.55;
  context.font = `${size}px ${family}`;
  return context.measureText(text).width;
};

/** Shorten text in the middle until it fits. */
const shortenToFit = (text: string, fits: (text: string) => boolean): string => {
  if (fits(text)) return text;
  for (let keep = text.length - 1; keep > 1; keep--) {
    const head = Math.ceil(keep / 2);
    const candidate = `${text.slice(0, head)}…${text.slice(text.length - (keep - head))}`;
    if (fits(candidate)) return candidate;
  }
  return "…";
};

/** Split text into two lines at the space that best balances them. */
const splitInTwo = (text: string, width: (text: string) => number): [string, string] => {
  let best: [string, string] = [text, ""];
  let bestWidth = Infinity;
  for (let i = 1; i < text.length; i++) {
    if (text[i] !== " ") continue;
    const lines: [string, string] = [text.slice(0, i), text.slice(i + 1)];
    const widest = Math.max(width(lines[0]), width(lines[1]));
    if (widest < bestWidth) {
      best = lines;
      bestWidth = widest;
    }
  }
  // No spaces: break in the middle.
  if (!best[1]) {
    const middle = Math.ceil(text.length / 2);
    best = [text.slice(0, middle), text.slice(middle)];
  }
  return best;
};

type TitleObject = {
  text?: string;
  font?: { size?: number; family?: string };
  pad?: { t?: number };
};

/** Return a layout whose title fits within ``plotWidth`` pixels. */
export const fitTitleToWidth = <T extends Partial<Layout>>(layout: T, plotWidth: number): T => {
  const title = layout.title as string | TitleObject | undefined;
  const text = typeof title === "string" ? title : title?.text;
  // Markup and TeX are left as they are: they cannot be measured or split here.
  if (!text || !plotWidth || /[<$]/.test(text)) return layout;

  const font = typeof title === "object" ? title.font : undefined;
  const size = font?.size ?? DEFAULT_FONT.size;
  const family = font?.family ?? DEFAULT_FONT.family;
  const width = (line: string) => textWidth(line, size, family);
  const room = plotWidth - 2 * SIDE_ROOM_PX;
  if (room <= 0 || width(text) <= room) return layout;

  const fits = (line: string) => width(line) <= room;
  const lines = splitInTwo(text, width).map((line) => shortenToFit(line, fits));
  const margin = layout.margin ?? {};
  const own = typeof title === "object" ? title : {};
  const lift = Math.round(size * SECOND_LINE_LIFT_EM);
  return {
    ...layout,
    title: {
      ...own,
      text: lines.join("<br>"),
      pad: { ...own.pad, t: (own.pad?.t ?? 0) + lift },
    },
    margin: {
      ...margin,
      t: (margin.t ?? 40) + Math.round(size * LINE_HEIGHT_EM) + lift,
    },
  };
};

// The color bar's title is an annotation that starts just right of the plot.
const COLORBAR_TITLE_NAME = "qimchi-colorbar-title";
const COLORBAR_TITLE_GAP = 0.02;
const COLORBAR_TITLE_PADDING_PX = 6;

type Annotation = {
  name?: string;
  text?: string;
  x?: number;
  xshift?: number;
  font?: { size?: number; family?: string };
};

/** Wrap text at spaces and shorten words that cannot fit. */
const wrapToFit = (text: string, fits: (line: string) => boolean): string[] => {
  const lines: string[] = [];
  let line = "";
  for (const word of text.split(" ")) {
    const joined = line ? `${line} ${word}` : word;
    if (fits(joined) || !line) {
      line = joined;
    } else {
      lines.push(line);
      line = word;
    }
  }
  if (line) lines.push(line);
  return lines.map((part) => shortenToFit(part, fits));
};

// TODO: Measure rendered TeX in the browser instead. This approximation
// depends on MathJax's output, but avoids the extra rendering work for now.

// MathJax's upright font is wider than the interface font.
const TEX_WIDTH_FACTOR = 1.15;

/** Approximate the displayed text of a TeX fragment for width measurement. */
const texPlain = (tex: string): string =>
  tex
    .replace(/\\(left|right)/g, "")
    .replace(/\\[ ;,]/g, " ")
    .replace(/\\backslash\{\}/g, "\\")
    .replace(/\\times/g, "×")
    .replace(/\\([_%&#{}$])/g, "$1")
    .replace(/\\[a-zA-Z]+/g, "")
    .replace(/[{}^]/g, "")
    .trim();

/** Return the index just past the brace that closes the one at ``open``. */
const closingBrace = (tex: string, open: number): number => {
  let depth = 0;
  for (let i = open; i < tex.length; i++) {
    if (tex[i] === "\\") {
      i++;
    } else if (tex[i] === "{") {
      depth++;
    } else if (tex[i] === "}" && --depth === 0) {
      return i + 1;
    }
  }
  return -1;
};

/**
 * Wrap a backend title such as ``$\mathrm{Label}\;\left(unit\right)$`` between
 * words without splitting the unit or scale. Return null for unsupported TeX.
 */
const wrapTexTitle = (text: string, fits: (line: string) => boolean): string | null => {
  if (!text.startsWith("$\\mathrm{") || !text.endsWith("$")) return null;
  const body = text.slice(1, -1);
  const labelEnd = closingBrace(body, "\\mathrm".length);
  if (labelEnd < 0) return null;
  const words = body
    .slice("\\mathrm{".length, labelEnd - 1)
    .split("\\ ")
    .filter(Boolean)
    .map((word) => ({ tex: word, word: true }));
  const rest = body.slice(labelEnd);
  if (rest && !rest.startsWith("\\;")) return null;
  const pieces = rest
    .split("\\;")
    .filter(Boolean)
    .map((piece) => ({ tex: piece, word: false }));
  const tokens = [...words, ...pieces];

  const render = (line: typeof tokens): string => {
    let out = "";
    let run: string[] = [];
    const flush = () => {
      if (run.length) out += `\\mathrm{${run.join("\\ ")}}`;
      run = [];
    };
    for (const token of line) {
      if (token.word) {
        run.push(token.tex);
      } else {
        flush();
        out += out ? `\\;${token.tex}` : token.tex;
      }
    }
    flush();
    return out;
  };
  const lineFits = (line: typeof tokens) => fits(texPlain(render(line)));

  const lines: (typeof tokens)[] = [];
  let line: typeof tokens = [];
  for (const token of tokens) {
    if (!line.length || lineFits([...line, token])) {
      line.push(token);
    } else {
      lines.push(line);
      line = [token];
    }
  }
  if (line.length) lines.push(line);
  if (lines.length < 2) return null;
  return `$\\begin{aligned}${lines.map((l) => `&${render(l)}`).join("\\\\")}\\end{aligned}$`;
};

/** Return a layout whose color bar title fits in the right margin. */
export const fitColorbarTitleToWidth = <T extends Partial<Layout>>(
  layout: T,
  plotWidth: number,
): T => {
  const annotations = layout.annotations as Annotation[] | undefined;
  const index = annotations?.findIndex((a) => a?.name === COLORBAR_TITLE_NAME) ?? -1;
  if (!annotations || index < 0 || !plotWidth) return layout;
  const annotation = annotations[index];
  const text = annotation.text;
  if (!text || text.includes("<")) return layout;
  const tex = text.includes("$");

  const margin = layout.margin ?? {};
  const right = margin.r ?? 80;
  // The widest the plot area can be; a wider y axis only moves it left.
  const plotArea = plotWidth - (margin.l ?? 80) - right;
  const gap =
    ((annotation.x ?? 1 + COLORBAR_TITLE_GAP) - 1) * Math.max(plotArea, 0) +
    (annotation.xshift ?? 0);
  const room = right - gap - COLORBAR_TITLE_PADDING_PX;
  const size = annotation.font?.size ?? DEFAULT_FONT.size;
  const family = annotation.font?.family ?? DEFAULT_FONT.family;
  const fits = (line: string) =>
    textWidth(line, size, family) * (tex ? TEX_WIDTH_FACTOR : 1) <= room;
  if (room <= 0) return layout;

  let wrapped: string | null;
  if (tex) {
    wrapped = wrapTexTitle(text, fits);
  } else {
    wrapped = fits(text) ? null : wrapToFit(text, fits).join("<br>");
  }
  if (wrapped === null) return layout;
  const fitted = [...annotations];
  fitted[index] = { ...annotation, text: wrapped };
  return { ...layout, annotations: fitted };
};

/** Fit both plot and color bar titles to ``plotWidth``. */
export const fitLayoutToWidth = <T extends Partial<Layout>>(layout: T, plotWidth: number): T =>
  fitColorbarTitleToWidth(fitTitleToWidth(layout, plotWidth), plotWidth);
