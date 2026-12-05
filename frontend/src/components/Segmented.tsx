/** A button group that allows one selection. */
const Segmented = <T extends string | number>({
  value,
  options,
  onChange,
  label,
  disabled = false,
}: {
  value: T;
  options: { value: T; label: string; title?: string }[];
  onChange: (value: T) => void;
  label: string;
  disabled?: boolean;
}) => (
  <div
    role="radiogroup"
    aria-label={label}
    aria-disabled={disabled || undefined}
    className={`flex w-full rounded-md border border-gray-300 ${disabled ? "opacity-50" : ""}`}
  >
    {options.map((option, index) => (
      <button
        key={String(option.value)}
        type="button"
        role="radio"
        aria-checked={value === option.value}
        title={option.title}
        disabled={disabled}
        onClick={() => onChange(option.value)}
        className={`min-w-0 flex-1 truncate whitespace-nowrap px-2 py-1 text-sm disabled:cursor-not-allowed ${index > 0 ? "border-l border-gray-300" : ""} ${
          value === option.value
            ? "bg-blue-600 text-white"
            : "text-gray-700 hover:bg-gray-100 qimchi-dark-hover-plain"
        }`}
      >
        {option.label}
      </button>
    ))}
  </div>
);

export default Segmented;
