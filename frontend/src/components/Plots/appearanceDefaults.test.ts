import { describe, expect, it } from "vitest";

import {
  appearanceOverrides,
  FACTORY_APPEARANCE_SETTINGS,
  mergeAppearanceDefaults,
} from "./appearanceDefaults";

const withColorscale = (colorscale: string) => ({
  ...FACTORY_APPEARANCE_SETTINGS,
  hmap: { colorscale, rangecolor: null },
});

describe("appearance overrides", () => {
  it("records only what differs from the defaults", () => {
    const settings = {
      ...withColorscale("plasma"),
      x: {
        ...FACTORY_APPEARANCE_SETTINGS.x,
        maj: { ...FACTORY_APPEARANCE_SETTINGS.x.maj, showgrid: true },
      },
    };

    expect(appearanceOverrides(settings, FACTORY_APPEARANCE_SETTINGS)).toEqual({
      hmap: { colorscale: "plasma" },
      x: { maj: { showgrid: true } },
    });
  });

  it("lets a changed default reach a plot that did not override it", () => {
    const overrides = { x: { maj: { showgrid: true } } };

    const effective = mergeAppearanceDefaults(withColorscale("cividis"), overrides);

    expect(effective.hmap?.colorscale).toBe("cividis");
    expect(effective.x.maj.showgrid).toBe(true);
  });

  it("keeps a fixed tick step and start, and drops values of the wrong type", () => {
    const overrides = { x: { maj: { dtick: 0.05, tick0: -1, nticks: "many" } } };

    const effective = mergeAppearanceDefaults(FACTORY_APPEARANCE_SETTINGS, overrides);

    expect(effective.x.maj.dtick).toBe(0.05);
    expect(effective.x.maj.tick0).toBe(-1);
    expect(effective.x.maj.nticks).toBe(FACTORY_APPEARANCE_SETTINGS.x.maj.nticks);
    expect(
      mergeAppearanceDefaults(FACTORY_APPEARANCE_SETTINGS, { x: { maj: { dtick: null } } }).x.maj
        .dtick,
    ).toBeNull();
  });

  it("keeps a plot's own color range, which has no default", () => {
    const overrides = { hmap: { rangecolor: [10, 90] } };

    expect(
      mergeAppearanceDefaults(FACTORY_APPEARANCE_SETTINGS, overrides).hmap?.rangecolor,
    ).toEqual([10, 90]);
  });
});
