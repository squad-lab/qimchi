import { sendClientLog } from "../services/diagnosticsAPI";

const HEARTBEAT_MS = 60_000;
const REPEAT_WINDOW_MS = 5_000;

type ChromeMemory = { usedJSHeapSize: number; totalJSHeapSize: number };

let installed = false;
const recent = new Map<string, number>();

/** Log a page error once per few seconds, however often it repeats. */
export function reportClientError(message: string, stack?: string, source?: string): void {
  const now = Date.now();
  for (const [key, time] of recent) {
    if (now - time > REPEAT_WINDOW_MS) recent.delete(key);
  }
  if (recent.has(message)) return;
  recent.set(message, now);
  void sendClientLog({ level: "error", message, stack, source });
}

const errorText = (reason: unknown): { message: string; stack?: string } =>
  reason instanceof Error
    ? { message: `${reason.name}: ${reason.message}`, stack: reason.stack }
    : { message: String(reason) };

/** Totals of the page's long tasks (over 50 ms) since the last heartbeat. */
export interface LongTaskTotals {
  long_tasks: number;
  long_task_ms: number;
  longest_task_ms: number;
}

export function createLongTaskCounter() {
  let totals: LongTaskTotals = { long_tasks: 0, long_task_ms: 0, longest_task_ms: 0 };
  return {
    add(durations: Iterable<number>) {
      for (const duration of durations) {
        totals.long_tasks += 1;
        totals.long_task_ms += duration;
        totals.longest_task_ms = Math.max(totals.longest_task_ms, duration);
      }
    },
    take(): LongTaskTotals {
      const taken = totals;
      totals = { long_tasks: 0, long_task_ms: 0, longest_task_ms: 0 };
      return taken;
    },
  };
}

/** Count long tasks when Chromium or WebView2 exposes them. */
function watchLongTasks(): ReturnType<typeof createLongTaskCounter> | null {
  if (
    typeof PerformanceObserver === "undefined" ||
    !PerformanceObserver.supportedEntryTypes?.includes("longtask")
  ) {
    return null;
  }
  const counter = createLongTaskCounter();
  try {
    new PerformanceObserver((list) =>
      counter.add(list.getEntries().map((entry) => entry.duration)),
    ).observe({ type: "longtask", buffered: true });
  } catch {
    return null;
  }
  return counter;
}

/**
 * Send uncaught page errors to the app log. Once a minute, also report the JS
 * heap and time spent in long tasks when Chromium or WebView2 exposes them.
 */
export function installClientLog(): void {
  if (installed || typeof window === "undefined") return;
  installed = true;

  window.addEventListener("error", (event) => {
    const { message, stack } = event.error ? errorText(event.error) : { message: event.message };
    const where = event.filename ? `${event.filename}:${event.lineno}` : undefined;
    reportClientError(message, stack, where);
  });
  window.addEventListener("unhandledrejection", (event) => {
    const { message, stack } = errorText(event.reason);
    reportClientError(`Unhandled rejection: ${message}`, stack);
  });

  const readMemory = () => (performance as Performance & { memory?: ChromeMemory }).memory;
  const longTasks = watchLongTasks();
  if (!readMemory() && !longTasks) return;

  let since = 0;
  window.setInterval(() => {
    const memory = readMemory();
    const now = performance.now();
    const busy = longTasks?.take();
    void sendClientLog({
      level: "info",
      heap_used: memory?.usedJSHeapSize,
      heap_total: memory?.totalJSHeapSize,
      ...(busy && busy.long_tasks > 0 ? { ...busy, period_ms: now - since } : {}),
    });
    since = now;
  }, HEARTBEAT_MS);
}
