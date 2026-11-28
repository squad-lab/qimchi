import { create } from "zustand";

interface SettingsModalState {
  isOpen: boolean;
  /** Section to show when opening, or undefined to keep the previous section. */
  section: string | undefined;
  open: (section?: string) => void;
  close: () => void;
  toggle: () => void;
}

/** Shared Settings state, allowing any panel to open a specific section. */
export const useSettingsModalStore = create<SettingsModalState>((set) => ({
  isOpen: false,
  section: undefined,
  open: (section) => set({ isOpen: true, section }),
  close: () => set({ isOpen: false, section: undefined }),
  toggle: () => set((state) => ({ isOpen: !state.isOpen, section: undefined })),
}));
