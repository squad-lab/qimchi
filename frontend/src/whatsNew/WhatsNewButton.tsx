import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { ExternalLink, Sparkles, X } from "lucide-react";

import Tooltip from "../components/Tooltip";
import { getSettings } from "../services/settingsAPI";
import { resolveSettings } from "../settings/userSettings";
import { useSettingsStore } from "../stores/settingsStore";
import { RELEASE_HIGHLIGHTS, releaseOf, shouldShowHighlights } from "./releaseHighlights";
import { useWhatsNewStore } from "./whatsNewStore";

const RELEASE = releaseOf(__QIMCHI_VERSION__);
const HIGHLIGHTS = RELEASE_HIGHLIGHTS[RELEASE] ?? [];
const PROMPT_MS = 12_000;
const CHANGELOG_URL = "https://gitlab.com/squad-lab/qimchi/-/blob/main/CHANGELOG.md";
const MARGIN = 8;

const rememberSeen = () => {
  const settings = useSettingsStore.getState();
  if (settings.settings.general.lastSeenVersion !== RELEASE) {
    settings.update(["general", "lastSeenVersion"], RELEASE);
  }
};

/** Show release highlights from the rail and briefly prompt when new highlights are available. */
const WhatsNewButton = ({ className }: { className: string }) => {
  const { isOpen, unseen, prompting } = useWhatsNewStore();
  const buttonRef = useRef<HTMLButtonElement>(null);
  const flyoutRef = useRef<HTMLDivElement>(null);
  const [anchor, setAnchor] = useState<{ left: number; top: number } | null>(null);
  const [flyoutTop, setFlyoutTop] = useState<number | null>(null);

  // Suppress the launch prompt in automated browsers, as the walkthrough does.
  useEffect(() => {
    if (navigator.webdriver) return;
    let cancelled = false;
    getSettings()
      .then(({ settings }) => {
        if (cancelled) return;
        const { general } = resolveSettings(settings);
        if (shouldShowHighlights(RELEASE, general.lastSeenVersion, general.walkthroughSeen)) {
          useWhatsNewStore.getState().markUnseen();
        } else if (general.lastSeenVersion !== RELEASE) {
          // New users see the walkthrough instead; start prompting them with the next release.
          rememberSeen();
        }
      })
      .catch(() => {
        // Do not prompt when the saved version cannot be determined.
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    if (!prompting) return;
    const timer = window.setTimeout(() => useWhatsNewStore.getState().dismissPrompt(), PROMPT_MS);
    return () => window.clearTimeout(timer);
  }, [prompting]);

  useLayoutEffect(() => {
    if (!isOpen && !prompting) return;
    const place = () => {
      const box = buttonRef.current?.getBoundingClientRect();
      if (box) setAnchor({ left: box.right + 8, top: box.top + box.height / 2 });
    };
    place();
    window.addEventListener("resize", place);
    return () => window.removeEventListener("resize", place);
  }, [isOpen, prompting]);

  useLayoutEffect(() => {
    if (!isOpen || !anchor || !flyoutRef.current) return;
    const height = flyoutRef.current.offsetHeight;
    setFlyoutTop(Math.max(MARGIN, Math.min(anchor.top - 24, window.innerHeight - height - MARGIN)));
  }, [isOpen, anchor]);

  useEffect(() => {
    if (!isOpen) return;
    const close = () => useWhatsNewStore.getState().close();
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.preventDefault();
      close();
    };
    const onPointerDown = (event: PointerEvent) => {
      const target = event.target as Node;
      if (!flyoutRef.current?.contains(target) && !buttonRef.current?.contains(target)) close();
    };
    window.addEventListener("keydown", onKeyDown, true);
    window.addEventListener("pointerdown", onPointerDown, true);
    return () => {
      window.removeEventListener("keydown", onKeyDown, true);
      window.removeEventListener("pointerdown", onPointerDown, true);
    };
  }, [isOpen]);

  if (HIGHLIGHTS.length === 0) return null;

  const toggle = () => {
    const store = useWhatsNewStore.getState();
    if (store.isOpen) {
      store.close();
    } else {
      rememberSeen();
      store.open();
    }
  };

  const button = (
    <button
      ref={buttonRef}
      type="button"
      onClick={toggle}
      aria-label="What's new"
      aria-expanded={isOpen}
      className={`${className} group qimchi-dark-hover-plain text-[#6ea030] hover:bg-green-50`}
    >
      <Sparkles
        size={17}
        className={`transition-transform duration-300 group-hover:rotate-12 group-hover:scale-110 ${
          unseen ? "qimchi-twinkle" : ""
        }`}
      />
      {unseen && (
        <span
          aria-hidden="true"
          className="absolute right-2.5 top-2 h-1.5 w-1.5 rounded-full bg-[#8cc63e]"
        />
      )}
    </button>
  );

  return (
    <>
      {/* Hide the redundant tooltip while the prompt or panel is visible. */}
      {isOpen || prompting ? (
        button
      ) : (
        <Tooltip content={`What's new in ${RELEASE}`} position="right">
          {button}
        </Tooltip>
      )}

      {anchor &&
        prompting &&
        !isOpen &&
        createPortal(
          <button
            type="button"
            onClick={toggle}
            data-qimchi-popup
            className="qimchi-slide-in fixed z-[1200] -translate-y-1/2 rounded-md border border-gray-200 bg-white px-2.5 py-1 text-xs font-medium text-gray-700 shadow-md hover:bg-gray-50"
            style={{ left: anchor.left, top: anchor.top }}
          >
            New in {RELEASE}
          </button>,
          document.body,
        )}

      {anchor &&
        isOpen &&
        createPortal(
          <div
            ref={flyoutRef}
            role="dialog"
            aria-label={`What's new in Qimchi ${RELEASE}`}
            data-qimchi-popup
            data-closes-on-escape
            className="qimchi-slide-in fixed z-[1200] flex max-h-[calc(100vh-1rem)] w-80 flex-col overflow-hidden rounded-lg border border-gray-200 bg-white shadow-lg"
            style={{
              left: anchor.left,
              top: flyoutTop ?? anchor.top - 24,
              visibility: flyoutTop === null ? "hidden" : undefined,
            }}
          >
            <div className="flex shrink-0 items-center gap-2 border-b border-gray-100 px-3 py-2">
              <Sparkles size={15} className="text-[#6ea030]" />
              <span className="flex-1 text-sm font-semibold text-gray-800">New in {RELEASE}</span>
              <button
                type="button"
                onClick={() => useWhatsNewStore.getState().close()}
                aria-label="Close"
                className="qimchi-dark-hover-plain rounded p-0.5 text-gray-400 hover:bg-gray-100 hover:text-gray-600"
              >
                <X size={14} />
              </button>
            </div>
            <ul className="min-h-0 space-y-2.5 overflow-y-auto px-3 py-2.5">
              {HIGHLIGHTS.map((highlight) => (
                <li key={highlight.title} className="flex gap-2">
                  <span
                    aria-hidden="true"
                    className="mt-[0.4rem] h-1.5 w-1.5 shrink-0 rounded-full bg-[#8cc63e]"
                  />
                  <div className="min-w-0">
                    <div className="text-[0.8125rem] font-semibold leading-snug text-gray-800">
                      {highlight.title}
                    </div>
                    <div className="mt-0.5 text-xs leading-relaxed text-gray-500">
                      {highlight.body}
                    </div>
                  </div>
                </li>
              ))}
            </ul>
            <a
              href={CHANGELOG_URL}
              target="_blank"
              rel="noreferrer noopener"
              className="flex shrink-0 items-center justify-center gap-1.5 border-t border-gray-100 px-3 py-2 text-xs font-medium text-blue-600 hover:bg-gray-50 hover:text-blue-700"
            >
              Full changelog
              <ExternalLink size={12} aria-hidden="true" />
            </a>
          </div>,
          document.body,
        )}
    </>
  );
};

export default WhatsNewButton;
