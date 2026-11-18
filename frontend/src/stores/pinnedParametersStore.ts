import { create } from "zustand";
import { persist } from "zustand/middleware";

/** Parameters pinned from Qanary snapshots or Elicit gates. */
interface PinnedParametersState {
  pinned: string[];
  /** Measurement whose values are shown in the floating window. */
  source: string | null;
  toggle: (name: string, source?: string) => void;
  unpin: (name: string) => void;
  clear: () => void;
}

export const usePinnedParametersStore = create<PinnedParametersState>()(
  persist(
    (set) => ({
      pinned: [],
      source: null,
      toggle: (name, source) =>
        set((state) =>
          state.pinned.includes(name)
            ? { pinned: state.pinned.filter((pinned) => pinned !== name) }
            : { pinned: [...state.pinned, name], source: source ?? state.source },
        ),
      unpin: (name) => set((state) => ({ pinned: state.pinned.filter((p) => p !== name) })),
      clear: () => set({ pinned: [], source: null }),
    }),
    { name: "pinned-parameters" },
  ),
);
