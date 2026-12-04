/** Default color for tags without a custom color. */
export const DEFAULT_TAG_COLOR = "#64748b";

/** Normalize a three- or six-digit hex color to "#aabbcc". */
export const normalizeHexColor = (text: string): string | null => {
  const hex = text.trim().replace(/^#/, "");
  if (/^[0-9a-f]{3}$/i.test(hex)) {
    return `#${[...hex].map((c) => c + c).join("")}`.toLowerCase();
  }
  return /^[0-9a-f]{6}$/i.test(hex) ? `#${hex}`.toLowerCase() : null;
};

/** Return the custom color when a measurement has exactly one colored tag. */
export const tagIconColor = (
  tagIds: number[] | undefined,
  tags: { id: number; color?: string | null }[],
): string | undefined => {
  if (tagIds?.length !== 1) return undefined;
  return tags.find((tag) => tag.id === tagIds[0])?.color ?? undefined;
};
