import { describe, expect, it } from "vitest";

import { createLongTaskCounter } from "./clientLog";

describe("createLongTaskCounter", () => {
  it("adds long-task durations and resets after the totals are read", () => {
    const counter = createLongTaskCounter();
    counter.add([60, 900]);
    counter.add([140]);

    expect(counter.take()).toEqual({ long_tasks: 3, long_task_ms: 1100, longest_task_ms: 900 });
    expect(counter.take()).toEqual({ long_tasks: 0, long_task_ms: 0, longest_task_ms: 0 });
  });
});
