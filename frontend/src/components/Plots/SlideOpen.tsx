import { useEffect, useRef, useState } from "react";

/** Plots listen for this event to resize immediately instead of waiting for a debounce. */
export const FIT_PLOTS_EVENT = "qimchi:fit-plots";

const DURATION_MS = 220;

/**
 * Keep a side panel mounted while its width animates in or out. Resize the
 * neighboring plot after the animation finishes.
 */
const SlideOpen = ({
  open,
  width,
  className = "",
  children,
}: {
  open: boolean;
  /** The panel's full width, as a CSS length. */
  width: string;
  className?: string;
  children: React.ReactNode;
}) => {
  const [mounted, setMounted] = useState(open);
  const [expanded, setExpanded] = useState(open);
  const frame = useRef(0);

  useEffect(() => {
    if (open) {
      setMounted(true);
      // Paint the closed state first so the opening transition can run.
      frame.current = requestAnimationFrame(() => {
        frame.current = requestAnimationFrame(() => setExpanded(true));
      });
    } else {
      setExpanded(false);
    }
    // Use a timer because transitionend does not fire when reduced motion disables transitions.
    const settle = window.setTimeout(() => {
      if (!open) setMounted(false);
      window.dispatchEvent(new Event(FIT_PLOTS_EVENT));
    }, DURATION_MS + 20);
    return () => {
      cancelAnimationFrame(frame.current);
      window.clearTimeout(settle);
    };
  }, [open]);

  if (!mounted) return null;
  return (
    <div
      className={`flex shrink-0 justify-end self-stretch overflow-hidden transition-[width] ease-out motion-reduce:transition-none ${className}`}
      style={{ width: expanded ? width : "0px", transitionDuration: `${DURATION_MS}ms` }}
    >
      <div className="flex shrink-0" style={{ width }}>
        {children}
      </div>
    </div>
  );
};

export default SlideOpen;
