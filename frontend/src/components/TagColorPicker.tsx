// Edit a tag color with the system picker or a hex value. Picker changes are
// saved when it closes; typed values are saved when submitted.
import { useEffect, useRef, useState } from "react";

import { DEFAULT_TAG_COLOR, normalizeHexColor } from "../utils/tagColors";

interface Props {
  name: string;
  color: string | null | undefined;
  onChange: (color: string | null) => void;
}

const TagColorPicker = ({ name, color, onChange }: Props) => {
  const [preview, setPreview] = useState(color ?? DEFAULT_TAG_COLOR);
  const [text, setText] = useState(color ?? "");
  const typed = normalizeHexColor(text);
  const pickerRef = useRef<HTMLInputElement>(null);

  const commit = (next: string | null) => {
    if (next === (color ?? null)) return;
    onChange(next);
  };

  // React fires onChange while the picker moves; the native change event fires
  // once when the picker closes.
  const commitRef = useRef(commit);
  commitRef.current = commit;
  useEffect(() => {
    const picker = pickerRef.current;
    if (!picker) return;
    const onClose = () => commitRef.current(picker.value);
    picker.addEventListener("change", onClose);
    return () => picker.removeEventListener("change", onClose);
  }, []);

  const commitText = () => {
    if (!text.trim()) return;
    if (typed) {
      setPreview(typed);
      setText(typed);
      commit(typed);
    }
  };

  return (
    <div
      className="mx-1 mb-1 flex items-center gap-2 rounded-md bg-gray-50 py-1.5 pl-7 pr-1.5 dark:bg-gray-700/50"
      role="group"
      aria-label={`Color for ${name}`}
    >
      <input
        ref={pickerRef}
        type="color"
        value={preview}
        onChange={(e) => {
          setPreview(e.target.value);
          setText(e.target.value);
        }}
        aria-label={`Pick a color for ${name}`}
        className="qimchi-color-well h-6 w-6 shrink-0 cursor-pointer rounded border border-gray-300 bg-transparent p-0 dark:border-gray-600"
      />
      <input
        value={text}
        onChange={(e) => setText(e.target.value)}
        onBlur={commitText}
        onKeyDown={(e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            commitText();
          }
        }}
        placeholder="#3b82f6"
        spellCheck={false}
        aria-label={`Hex color for ${name}`}
        aria-invalid={Boolean(text.trim()) && !typed}
        className={`h-6 w-20 min-w-0 rounded border bg-white px-1.5 font-mono text-xs dark:bg-gray-800 ${
          text.trim() && !typed ? "border-red-400" : "border-gray-300 dark:border-gray-600"
        }`}
      />
      <button
        type="button"
        onClick={() => {
          setPreview(DEFAULT_TAG_COLOR);
          setText("");
          commit(null);
        }}
        disabled={!color}
        className="ml-auto h-6 shrink-0 rounded border border-gray-300 bg-white px-2 text-xs font-medium text-gray-700 hover:bg-gray-100 disabled:cursor-default disabled:opacity-50 disabled:hover:bg-white dark:border-gray-600 dark:bg-gray-800 dark:text-gray-200 dark:hover:bg-gray-700"
      >
        No color
      </button>
    </div>
  );
};

export default TagColorPicker;
