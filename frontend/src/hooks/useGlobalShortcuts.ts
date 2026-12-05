import { useEffect, useRef } from "react";

export const isEditableTarget = (target: EventTarget | null): boolean => {
  if (!(target instanceof HTMLElement)) {
    return false;
  }

  const tagName = target.tagName.toLowerCase();
  if (tagName === "input" || tagName === "textarea" || tagName === "select") {
    const inputTarget = target as HTMLInputElement;
    if (
      tagName === "input" &&
      (inputTarget.type === "checkbox" ||
        inputTarget.type === "radio" ||
        inputTarget.type === "range" ||
        inputTarget.type === "color")
    ) {
      return false;
    }
    return true;
  }

  if (target.isContentEditable) {
    return true;
  }

  return Boolean(target.closest("[contenteditable='true'], [role='textbox']"));
};

export type ShortcutAction =
  | "plot"
  | "heatmap"
  | "lineplot"
  | "toggle-sidebar"
  | "toggle-metadata"
  | "toggle-notes"
  | "show-explorer"
  | "show-metadata"
  | "show-notes"
  | "show-live"
  | "toggle-basket"
  | "toggle-composer"
  | "toggle-explorer-expanded"
  | "clear-composer"
  | "clear-basket"
  | "clear-viewer"
  | "refresh-dir"
  | "select-plot-1"
  | "select-plot-2"
  | "select-plot-3"
  | "select-plot-4"
  | "select-plot-5"
  | "select-plot-6"
  | "select-plot-7"
  | "select-plot-8"
  | "select-plot-9"
  | "selected-enter-linecut"
  | "selected-open-filters"
  | "selected-open-appearance"
  | "selected-toggle-maximize"
  | "selected-toggle-bgcorr"
  | "selected-swap-axes"
  | "selected-toggle-color-histogram"
  | "selected-reset-plot"
  | "selected-send-to-notes"
  | "selected-export-images"
  | "selected-remove-plot"
  | "basket-previous"
  | "basket-next"
  | "basket-first"
  | "basket-last"
  | "basket-extend-previous"
  | "basket-extend-next"
  | "basket-extend-first"
  | "basket-extend-last"
  | "basket-focus-previous"
  | "basket-focus-next"
  | "basket-toggle"
  | "basket-select-all"
  | "dataset-previous"
  | "dataset-next"
  | "toggle-help"
  | "toggle-settings"
  | "escape";

export type ShortcutScope = "basket";

interface ShortcutConfig {
  action: ShortcutAction;
  alt?: boolean;
  shift?: boolean;
  /** Require Ctrl, or Cmd on macOS. */
  ctrl?: boolean;
  /** Required `data-shortcut-scope` value on the focused element. */
  scope?: ShortcutScope;
  /** Allow repeated keydown events while the key is held. */
  repeat?: boolean;
}

// Single-file mapping for all global shortcuts
export const KEYBOARD_SHORTCUTS: Record<string, ShortcutConfig | ShortcutConfig[]> = {
  escape: { action: "escape" },
  esc: { action: "escape" },
  p: { action: "plot" },
  l: { action: "lineplot" },
  f: [
    { action: "selected-open-filters" },
    { action: "toggle-explorer-expanded", shift: true }, // Shift+F
  ],
  a: [
    { action: "selected-open-appearance" },
    { action: "basket-select-all", ctrl: true, scope: "basket" },
  ],
  b: [
    { action: "selected-toggle-bgcorr" },
    { action: "toggle-basket", alt: true }, // Alt+B
    { action: "clear-basket", alt: true, shift: true }, // Alt+Shift+B
  ],
  s: [
    { action: "selected-swap-axes" },
    { action: "toggle-settings", shift: true }, // Shift+S
  ],
  x: { action: "selected-enter-linecut", shift: true },
  z: { action: "selected-toggle-color-histogram" },
  // Bare digits pick a plot; Alt+digit opens the matching sidebar pane.
  "1": [{ action: "select-plot-1" }, { action: "show-explorer", alt: true }],
  "2": [{ action: "select-plot-2" }, { action: "show-metadata", alt: true }],
  "3": [{ action: "select-plot-3" }, { action: "show-notes", alt: true }],
  "4": [{ action: "select-plot-4" }, { action: "show-live", alt: true }],
  "5": { action: "select-plot-5" },
  "6": { action: "select-plot-6" },
  "7": { action: "select-plot-7" },
  "8": { action: "select-plot-8" },
  "9": { action: "select-plot-9" },
  m: [{ action: "selected-toggle-maximize" }, { action: "toggle-metadata", shift: true }],
  e: [{ action: "selected-export-images" }, { action: "toggle-sidebar", shift: true }],
  n: [{ action: "selected-send-to-notes" }, { action: "toggle-notes", shift: true }],
  r: [{ action: "selected-reset-plot" }, { action: "refresh-dir", shift: true }],
  c: [
    { action: "toggle-composer", alt: true }, // Alt+C
    { action: "clear-composer", alt: true, shift: true }, // Alt+Shift+C
  ],
  v: { action: "clear-viewer", alt: true, shift: true }, // Alt+Shift+V
  h: [
    { action: "heatmap" },
    { action: "toggle-help", shift: true }, // Shift+H
  ],
  delete: { action: "selected-remove-plot" },
  arrowup: { action: "dataset-previous", alt: true }, // Alt+Up
  arrowdown: { action: "dataset-next", alt: true }, // Alt+Down
  arrowleft: [
    { action: "basket-previous", scope: "basket", repeat: true },
    { action: "basket-extend-previous", shift: true, scope: "basket", repeat: true },
    { action: "basket-focus-previous", ctrl: true, scope: "basket", repeat: true },
  ],
  arrowright: [
    { action: "basket-next", scope: "basket", repeat: true },
    { action: "basket-extend-next", shift: true, scope: "basket", repeat: true },
    { action: "basket-focus-next", ctrl: true, scope: "basket", repeat: true },
  ],
  home: [
    { action: "basket-first", scope: "basket" },
    { action: "basket-extend-first", shift: true, scope: "basket" },
  ],
  end: [
    { action: "basket-last", scope: "basket" },
    { action: "basket-extend-last", shift: true, scope: "basket" },
  ],
  " ": [
    { action: "basket-toggle", scope: "basket" },
    { action: "basket-toggle", ctrl: true, scope: "basket" },
  ],
};

const scopeOf = (target: EventTarget | null): string | undefined =>
  target instanceof HTMLElement ? target.dataset.shortcutScope : undefined;

// macOS composes Option+<key> into a different character, so e.key never
// matches an Alt shortcut there. e.code names the physical key and is
// unaffected, so fall back to it while Alt is held. Only while Alt is held:
// on non-QWERTY layouts e.code is the QWERTY position, not the printed key,
// and using it for bare letters would fire the wrong shortcut.
const physicalKey = (e: KeyboardEvent): string | null => {
  const code = e.code;
  if (/^Key[A-Z]$/.test(code)) return code.slice(3).toLowerCase();
  if (/^Digit[0-9]$/.test(code)) return code.slice(5);
  if (/^Numpad[0-9]$/.test(code)) return code.slice(6);
  return null;
};

export const useGlobalShortcutsInit = () => {
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      const key = e.key.toLowerCase();
      if (e.defaultPrevented && (key === "escape" || key === "esc")) return;
      const altKey = e.altKey ? physicalKey(e) : null;
      // Always allow Escape, even when an input/textarea has focus.
      if (key !== "escape" && key !== "esc" && isEditableTarget(e.target)) {
        return;
      }
      const ctrl = e.ctrlKey || e.metaKey;
      const scope = scopeOf(e.target);

      // Physical key first, composed character second: on a non-QWERTY layout
      // e.code is the QWERTY position, so e.key stays the fallback.
      const candidates = altKey && altKey !== key ? [altKey, key] : [key];

      for (const candidate of candidates) {
        const rawConfig = KEYBOARD_SHORTCUTS[candidate];
        if (!rawConfig) continue;
        const configs = Array.isArray(rawConfig) ? rawConfig : [rawConfig];
        for (const config of configs) {
          const requiresAlt = config.alt || false;
          const requiresShift = config.shift || false;
          if (config.scope !== undefined && config.scope !== scope) continue;
          if (ctrl !== (config.ctrl || false) || (e.repeat && !config.repeat)) continue;

          if (e.altKey === requiresAlt && e.shiftKey === requiresShift) {
            e.preventDefault();
            window.dispatchEvent(new CustomEvent(`qimchi:shortcut:${config.action}`));
            return;
          }
        }
      }
    };

    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, []);
};

export const useShortcut = (action: ShortcutAction, callback: () => void) => {
  const callbackRef = useRef(callback);

  useEffect(() => {
    callbackRef.current = callback;
  }, [callback]);

  useEffect(() => {
    const handler = () => callbackRef.current();
    const eventName = `qimchi:shortcut:${action}`;

    window.addEventListener(eventName, handler);
    return () => window.removeEventListener(eventName, handler);
  }, [action]);
};
