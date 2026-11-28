import type { FilterListSettings } from "../settings/userSettings";

export interface FilterLayout {
  /** Every filter offered for the plot type, in the user's preferred order. */
  order: string[];
  hidden: Set<string>;
}

/**
 * Merge the saved order with the built-in order. Filters absent from saved
 * settings, including filters added in a later version, follow in built-in order.
 */
export function filterLayout(available: string[], prefs: FilterListSettings): FilterLayout {
  const offered = new Set(available);
  const saved = prefs.order.filter((key) => offered.has(key));
  const listed = new Set(saved);
  return {
    order: [...saved, ...available.filter((key) => !listed.has(key))],
    hidden: new Set(prefs.hidden.filter((key) => offered.has(key))),
  };
}

/** Return an empty list for the built-in order, otherwise the order to save. */
export function orderToStore(available: string[], order: string[]): string[] {
  return order.join() === available.join() ? [] : order;
}

/** Update hidden keys while preserving filters unavailable in the current list. */
export function hiddenToStore(prefs: FilterListSettings, key: string, hide: boolean): string[] {
  const rest = prefs.hidden.filter((item) => item !== key);
  return hide ? [...rest, key] : rest;
}
