import { render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { BasketItem } from "./Basket";
import PinnedParameters from "./PinnedParameters";
import { fetchPinnedParameters } from "../services/parametersAPI";
import { usePinnedParametersStore } from "../stores/pinnedParametersStore";

vi.mock("../services/parametersAPI", () => ({
  fetchPinnedParameters: vi.fn(async (_path: string, names: string[]) =>
    names.map((name) => ({ name, label: name, display: "0 V" })),
  ),
}));

const item = (name: string): BasketItem => ({
  id: name,
  name,
  path: `/data/${name}.nc`,
  type: "file",
});
const pinchoff = item("LS_Pinchoff");
const newer = item("bias_vs_gates");

describe("PinnedParameters", () => {
  beforeEach(() => {
    vi.mocked(fetchPinnedParameters).mockClear();
    usePinnedParametersStore.setState({ pinned: [], source: null });
  });

  it("shows the measurement the parameters were pinned from", async () => {
    usePinnedParametersStore.getState().toggle("EM", pinchoff.path);

    render(<PinnedParameters basketItems={[pinchoff, newer]} />);

    expect(screen.getByText("LS_Pinchoff")).toBeInTheDocument();
    await waitFor(() => expect(fetchPinnedParameters).toHaveBeenCalledWith(pinchoff.path, ["EM"]));
  });

  it("falls back to the newest measurement when the source leaves the Basket", async () => {
    usePinnedParametersStore.getState().toggle("EM", "/data/gone.nc");

    render(<PinnedParameters basketItems={[pinchoff, newer]} />);

    expect(screen.getByText("bias_vs_gates")).toBeInTheDocument();
    await waitFor(() => expect(fetchPinnedParameters).toHaveBeenCalledWith(newer.path, ["EM"]));
  });
});
