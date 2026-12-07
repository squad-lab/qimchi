export interface Highlight {
  title: string;
  body: string;
}

/** Short highlights keyed by release. */
export const RELEASE_HIGHLIGHTS: Record<string, Highlight[]> = {
  "0.7.4": [
    { title: "Shared panels", body: "Filters and Appearance follow the selected plot." },
    {
      title: "New filters",
      body: "Use FFT, Butterworth, Sobel Edges, Find Lines, and Line Direction.",
    },
    {
      title: "Custom Filters menu",
      body: "Choose which filters appear and arrange them in the order you prefer.",
    },
    { title: "Color histogram", body: "Press Z on a heat map to set its color range." },
    { title: "Plot setups", body: "Reuse a set of plots with other measurements." },
    {
      title: "Better QCoDeS and Elicit support",
      body: "Keep dataset axes, names, metadata, and units when loading and plotting.",
    },
    {
      title: "Slider mean and standard deviation",
      body: "Reduce a slider dimension by its mean or sample standard deviation.",
    },
    {
      title: "Smoother plotting workflow",
      body: "Basket selection, Composer plotting, and shared plot panels behave more consistently.",
    },
    {
      title: "Marks that follow your files",
      body: "Hearts, tags, and notes stay with a measurement when you rename or move it.",
    },
    { title: "Tag colors", body: "Give each tag a color from the tag menu." },
    { title: "Measurement dates", body: "Each plot shows when its measurement started." },
  ],
};

/** Return the release number without a leading "v" or pre-release suffix. */
export const releaseOf = (version: string): string => version.replace(/^v/, "").split(/[-+]/)[0];

const parts = (version: string) => releaseOf(version).split(".").map(Number);

/** Compare two releases, returning a negative value, zero, or a positive value. */
export const compareReleases = (a: string, b: string): number => {
  const [left, right] = [parts(a), parts(b)];
  for (let i = 0; i < Math.max(left.length, right.length); i += 1) {
    const difference = (left[i] || 0) - (right[i] || 0);
    if (difference) return difference;
  }
  return 0;
};

/** Return whether the current release has highlights the user has not opened. */
export const shouldShowHighlights = (
  current: string,
  lastSeen: string,
  walkthroughSeen: boolean,
): boolean =>
  walkthroughSeen &&
  RELEASE_HIGHLIGHTS[releaseOf(current)] !== undefined &&
  (lastSeen === "" || compareReleases(lastSeen, current) < 0);
