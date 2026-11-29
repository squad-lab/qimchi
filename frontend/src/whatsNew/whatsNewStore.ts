import { create } from "zustand";

interface WhatsNewState {
  isOpen: boolean;
  /** Whether the current release has highlights the user has not opened. */
  unseen: boolean;
  /** Whether the launch prompt beside the rail button is visible. */
  prompting: boolean;
  open: () => void;
  close: () => void;
  markUnseen: () => void;
  dismissPrompt: () => void;
}

export const useWhatsNewStore = create<WhatsNewState>()((set) => ({
  isOpen: false,
  unseen: false,
  prompting: false,
  open: () => set({ isOpen: true, unseen: false, prompting: false }),
  close: () => set({ isOpen: false }),
  markUnseen: () => set({ unseen: true, prompting: true }),
  dismissPrompt: () => set({ prompting: false }),
}));
