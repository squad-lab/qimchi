import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import axios from "axios";
import { PROD_BACKEND_URL } from "./config";

// Local imports
import BaseLayout from "./components/BaseLayout";
import Sidebar from "./components/Sidebar";
import SidebarRail from "./components/SidebarRail";
import Viewer from "./components/Viewer";
import ErrorBoundary from "./components/ErrorBoundary";
import { ToastProvider } from "./components/Toast";
import { TreeNode } from "./components/treeUtils";
import { BasketItem } from "./components/Basket";
import { AttrData } from "./components/interfaces";
import { useSidebarStore } from "./stores/sidebarStore";
import { useThemeStore } from "./stores/themeStore";
import HelpModal from "./components/HelpModal";
import SettingsModal from "./components/SettingsModal";
import { useSettingsModalStore } from "./stores/settingsModalStore";
import PinnedParameters from "./components/PinnedParameters";
import UpdateDialog from "./components/UpdateDialog";
import BugReportModal from "./components/BugReportModal";
import { useDesktopUpdates } from "./hooks/useDesktopUpdates";
import { useShortcut } from "./hooks/useGlobalShortcuts";
import { isDatasetPath, detectDatasetKind } from "./utils/datasetPaths";
import { useToast } from "./hooks/useToast";
import { BASKET_FULL_MESSAGE, MAX_BASKET_ITEMS } from "./utils/basketLimit";
import { useSettingsStore } from "./stores/settingsStore";
import { useSettingsSync } from "./hooks/useSettingsSync";
import Walkthrough from "./walkthrough/Walkthrough";
import { useWalkthroughStore } from "./walkthrough/walkthroughStore";
import { isHeldBackByWalkthrough } from "./walkthrough/steps";
import { isPathTrashed, useLibraryStore } from "./stores/libraryStore";
import { readSessionValue, SESSION_KEYS, writeSessionValue } from "./utils/sessionRestore";
import {
  EMPTY_SELECTION,
  parseSelection,
  reconcileSelection,
  selectOnly,
  type BasketSelection,
} from "./utils/basketSelection";

// Browser default, and what the rem-based Tailwind scales assume at 100%.
const BASE_FONT_SIZE_PX = 16;

const AppContent: React.FC = () => {
  const [basketItems, setBasketItems] = useState<BasketItem[]>(() =>
    readSessionValue<BasketItem[]>(SESSION_KEYS.basket, []),
  );
  // Several adds can run in one event (a multi-selection, a drop), before the
  // state re-renders, so the limit is checked against this synchronous copy.
  const basketItemsRef = useRef<BasketItem[]>(basketItems);
  const [basketSelection, setBasketSelection] = useState<BasketSelection>(() =>
    reconcileSelection(
      parseSelection(readSessionValue<unknown>(SESSION_KEYS.basketSelection, EMPTY_SELECTION)),
      [],
      basketItems.map((item) => item.id),
    ),
  );
  const lastLimitWarningRef = useRef(0);
  const { showToast } = useToast();
  const [selectedNode, setSelectedNode] = useState<TreeNode | null>(null);
  const [loadingAttributes, setLoadingAttributes] = useState<Set<string>>(new Set());
  const [notesSelectedItemId, setNotesSelectedItemId] = useState<string | null>(null);
  const [isHelpOpen, setIsHelpOpen] = useState(false);
  const isSettingsOpen = useSettingsModalStore((state) => state.isOpen);
  const settingsSection = useSettingsModalStore((state) => state.section);
  const { open: openSettings, close: closeSettings } = useSettingsModalStore.getState();
  const [isBugReportOpen, setIsBugReportOpen] = useState(false);
  const { setSidebarCollapsed, setNotesCollapsed, updateExplorerState } = useSidebarStore();
  const theme = useThemeStore((state) => state.theme);
  const zoomLevel = useSettingsStore((state) => state.settings.general.zoom);
  useSettingsSync();
  useDesktopUpdates();

  useLayoutEffect(() => {
    const root = document.documentElement;

    // Disable transitions so a theme change renders in one frame.
    root.classList.add("qimchi-theme-switching");
    root.classList.toggle("dark", theme === "dark");
    void root.offsetWidth;
    root.classList.remove("qimchi-theme-switching");
  }, [theme]);

  // Use root font size for zoom to keep layout and pointer coordinates aligned.
  useLayoutEffect(() => {
    document.documentElement.style.fontSize = `${BASE_FONT_SIZE_PX * zoomLevel}px`;
  }, [zoomLevel]);

  const datasetKeys = useMemo(
    () =>
      basketItems.map((item) => ({
        id: item.id,
        key: item.path
          .replace(/\\/g, "/")
          .replace(/^memory:\/\//, "")
          .split("/")
          .pop()
          ?.replace(/\.(zarr|nc|h5|hdf5|csv|txt|dat)$/i, "")
          .toLowerCase(),
      })),
    [basketItems],
  );

  const openNotesPanel = useCallback(
    (openPanel: boolean) => {
      if (!openPanel) return;
      setSidebarCollapsed(false);
      setNotesCollapsed(false);
    },
    [setNotesCollapsed, setSidebarCollapsed],
  );

  const handleSelectNode = (node: TreeNode) => {
    // console.log("Selected node:", node);
    setSelectedNode(node);
  };

  const handleOpenNotes = async (node: TreeNode) => {
    openNotesPanel(true);

    // First, ensure the item is in the basket
    const existingItem = basketItems.find((item) => item.id === node.id);
    if (!existingItem) {
      // Add to basket if not already there
      const newBasketItem: BasketItem = {
        id: node.id,
        name: node.name,
        path: node.path,
        type: node.type,
        size: node.size,
        timestamp: node.timestamp,
        tags: node.tags,
      };

      if (!handleAddToBasket(newBasketItem)) return;

      // Load attributes for the new item
      try {
        handleStartLoadingAttributes(node.id);

        const response = await axios.post(`${PROD_BACKEND_URL}/load-attrs/`, {
          path: node.path,
        });

        handleUpdateBasketItemAttributes(node.id, response.data);
        console.log("Attributes loaded for item:", node.id, response.data);
      } catch (error) {
        console.error("Error loading attributes:", error);
        // Remove from loading state even if failed
        setLoadingAttributes((prev) => {
          const newSet = new Set(prev);
          newSet.delete(node.id);
          return newSet;
        });
      }
    }

    // Set the notes to show this item
    setNotesSelectedItemId(node.id);
  };

  const handleOpenSampleNotes = (node: TreeNode) => {
    openNotesPanel(true);
    window.dispatchEvent(
      new CustomEvent("notes:select-sample", {
        detail: { samplePath: node.path },
      }),
    );
  };

  const handleOpenNotesFromBasketItem = (item: BasketItem) => {
    openNotesPanel(true);
    setNotesSelectedItemId(item.id);
  };

  const handleNotesSelectedItemChange = (itemId: string | null) => {
    setNotesSelectedItemId(itemId);
  };

  // Update selection whenever Basket contents change.
  const commitBasket = (next: BasketItem[], select?: string) => {
    const before = basketItemsRef.current.map((item) => item.id);
    basketItemsRef.current = next;
    setBasketItems(next);
    setBasketSelection((selection) =>
      select
        ? selectOnly(select)
        : reconcileSelection(
            selection,
            before,
            next.map((item) => item.id),
          ),
    );
  };
  const commitBasketRef = useRef(commitBasket);
  commitBasketRef.current = commitBasket;

  // Returns whether the item was newly added, so callers skip loading its attributes otherwise.
  const handleAddToBasket = (item: BasketItem): boolean => {
    try {
      // Validate item before adding
      if (!item || !item.id || !item.name || !item.path) {
        console.error("Invalid item passed to handleAddToBasket:", item);
        return false;
      }

      if (isHeldBackByWalkthrough(item.path)) {
        showToast("Not yet! This one is a surprise for later in the walkthrough.", "info", 4000);
        return false;
      }

      const { statesByPath, virtualParents } = useLibraryStore.getState();
      if (isPathTrashed(statesByPath, item.path, virtualParents)) {
        showToast(
          "Restore this measurement or its parent folder before adding it to the Basket.",
          "warning",
          4000,
          "Trashed measurement",
        );
        return false;
      }

      const current = basketItemsRef.current;
      if (current.some((existing) => existing.id === item.id)) {
        return false;
      }
      if (current.length >= MAX_BASKET_ITEMS) {
        // One warning for a whole multi-item add, not one per item.
        const now = Date.now();
        if (now - lastLimitWarningRef.current > 2000) {
          lastLimitWarningRef.current = now;
          showToast(BASKET_FULL_MESSAGE, "warning", 6000, "Basket");
        }
        return false;
      }

      // Prepend so newly added items appear at the beginning of the basket.
      commitBasket([item, ...current], item.id);
      // Keep Notes dropdown aligned to the latest added basket item.
      setNotesSelectedItemId(item.id);
      return true;
    } catch (error) {
      console.error("Error adding item to basket:", error);
      return false;
    }
  };

  useEffect(() => {
    const handleNotesOpen = (event: Event) => {
      const customEvent = event as CustomEvent<{
        datasetPath?: string;
        openPanel?: boolean;
      }>;
      const datasetPath = customEvent.detail?.datasetPath;
      if (!datasetPath) return;

      const key = datasetPath
        .replace(/\\/g, "/")
        .replace(/^memory:\/\//, "")
        .split("/")
        .pop()
        ?.replace(/\.(zarr|nc|h5|hdf5|csv|txt|dat)$/i, "")
        .toLowerCase();

      const matched = datasetKeys.find((entry) => entry.key === key);
      if (!matched) return;

      openNotesPanel(customEvent.detail?.openPanel !== false);
      setNotesSelectedItemId(matched.id);
    };

    window.addEventListener("notes:open", handleNotesOpen as EventListener);
    return () => {
      window.removeEventListener("notes:open", handleNotesOpen as EventListener);
    };
  }, [datasetKeys, openNotesPanel]);

  const handleRemoveBasketItem = (id: string) => {
    commitBasket(basketItemsRef.current.filter((item) => item.id !== id));
  };

  const handleClearBasket = () => {
    commitBasket([]);
  };

  const handleUpdateBasketItemAttributes = (itemId: string, attributes: AttrData) => {
    const next = basketItemsRef.current.map((item) =>
      item.id === itemId ? { ...item, attributes } : item,
    );
    basketItemsRef.current = next;
    setBasketItems(next);
    // Remove from loading state when attributes are loaded
    setLoadingAttributes((prev) => {
      const newSet = new Set(prev);
      newSet.delete(itemId);
      return newSet;
    });
  };

  const handleStartLoadingAttributes = (itemId: string) => {
    setLoadingAttributes((prev) => new Set(prev).add(itemId));
  };

  const loadAttributes = (item: BasketItem) => {
    handleStartLoadingAttributes(item.id);
    axios
      .post(`${PROD_BACKEND_URL}/load-attrs/`, { path: item.path })
      .then((response) => handleUpdateBasketItemAttributes(item.id, response.data))
      .catch((error) => {
        console.error("Attribute load failed:", error);
        setLoadingAttributes((prev) => {
          const next = new Set(prev);
          next.delete(item.id);
          return next;
        });
      });
  };

  const addDatasetToBasket = (item: BasketItem) => {
    if (handleAddToBasket(item)) loadAttributes(item);
  };

  // Store basket items without attributes, then reload them after restoration.
  useEffect(() => {
    writeSessionValue(
      SESSION_KEYS.basket,
      basketItems.map((item) => ({ ...item, attributes: undefined })),
    );
  }, [basketItems]);

  useEffect(() => {
    for (const item of basketItemsRef.current) {
      if (item.type === "file" && !item.attributes) loadAttributes(item);
    }
    // Load attributes for items restored at startup.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    writeSessionValue(SESSION_KEYS.basketSelection, basketSelection);
  }, [basketSelection]);

  const addDatasetToBasketRef = useRef(addDatasetToBasket);
  addDatasetToBasketRef.current = addDatasetToBasket;

  const registerWalkthrough = useWalkthroughStore((state) => state.registerBridge);
  const walkthroughActive = useWalkthroughStore((state) => state.active);
  useEffect(() => {
    useWalkthroughStore.getState().setPaused(isHelpOpen || isSettingsOpen || isBugReportOpen);
  }, [isBugReportOpen, isHelpOpen, isSettingsOpen]);
  // Close auxiliary modals when the walkthrough starts.
  useEffect(() => {
    if (!walkthroughActive) return;
    setIsHelpOpen(false);
    closeSettings();
    setIsBugReportOpen(false);
  }, [walkthroughActive, closeSettings]);
  useEffect(
    () =>
      registerWalkthrough({
        addToBasket: (item) => addDatasetToBasketRef.current(item),
        basketItems: () => basketItemsRef.current,
        removeFromBasket: (id) =>
          commitBasketRef.current(basketItemsRef.current.filter((item) => item.id !== id)),
        clearBasket: () => commitBasketRef.current([]),
      }),
    [registerWalkthrough],
  );

  const handleCycleDataset = (direction: "prev" | "next") => {
    // DirTree owns cycling; Viewer reacts to the Basket update.
    console.log(`Cycling dataset: ${direction}`);
  };

  useShortcut("toggle-help", () => setIsHelpOpen((prev) => !prev));
  useShortcut("toggle-settings", () => useSettingsModalStore.getState().toggle());

  // TODO: WIP <:egg:>
  // Deep-link open (used by the open_in_qimchi MCP tool). On first load, read
  // ?dataset=<abs path> or ?folder=<abs path> from the URL:
  //   - dataset: add it to the basket + load attrs; Viewer auto-plots defaults.
  //   - folder:  root the Explorer there (same as the Explorer's path box).
  // The params are stripped afterwards so a manual reload doesn't re-trigger.
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const datasetParam = params.get("dataset");
    const folderParam = params.get("folder");
    if (!datasetParam && !folderParam) return;

    const url = new URL(window.location.href);
    url.searchParams.delete("dataset");
    url.searchParams.delete("folder");
    window.history.replaceState({}, "", url.toString());

    if (folderParam) {
      setSidebarCollapsed(false);
      updateExplorerState({ path: folderParam, submittedPath: folderParam });
    }

    if (datasetParam && isDatasetPath(datasetParam)) {
      const name =
        datasetParam.replace(/\\/g, "/").replace(/\/+$/, "").split("/").pop() || datasetParam;
      addDatasetToBasket({
        id: datasetParam,
        name,
        path: datasetParam,
        type: "file",
        tags: [detectDatasetKind(datasetParam)],
      });
    }
    // Run once on mount; handlers are stable for this purpose.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return (
    <>
      <ErrorBoundary>
        <BaseLayout
          rail={
            <SidebarRail
              onOpenHelp={() => setIsHelpOpen(true)}
              onOpenBugReport={() => {
                setIsHelpOpen(false);
                closeSettings();
                setIsBugReportOpen(true);
              }}
              onOpenSettings={(section) => {
                openSettings(section);
              }}
            />
          }
          sidebar={
            <ErrorBoundary>
              <Sidebar
                onSelectNode={handleSelectNode}
                basketItems={basketItems}
                onRemoveBasketItem={handleRemoveBasketItem}
                onAddToBasket={handleAddToBasket}
                onUpdateBasketItemAttributes={handleUpdateBasketItemAttributes}
                onStartLoadingAttributes={handleStartLoadingAttributes}
                loadingAttributes={loadingAttributes}
                onOpenNotes={handleOpenNotes}
                onOpenSampleNotes={handleOpenSampleNotes}
                notesSelectedItemId={notesSelectedItemId}
                onNotesSelectedItemChange={handleNotesSelectedItemChange}
                onCycleDataset={handleCycleDataset}
              />
            </ErrorBoundary>
          }
          viewer={
            <ErrorBoundary>
              <Viewer
                onSelectNode={handleSelectNode}
                basketItems={basketItems}
                basketSelection={basketSelection}
                onBasketSelectionChange={setBasketSelection}
                onRemoveBasketItem={handleRemoveBasketItem}
                onClearBasket={handleClearBasket}
                onAddToBasket={handleAddToBasket}
                selectedNode={selectedNode}
                loadingAttributes={loadingAttributes}
                onStartLoadingAttributes={handleStartLoadingAttributes}
                onUpdateBasketItemAttributes={handleUpdateBasketItemAttributes}
                onOpenNotesItem={handleOpenNotesFromBasketItem}
              />
            </ErrorBoundary>
          }
        />
      </ErrorBoundary>
      <HelpModal
        isOpen={isHelpOpen}
        onClose={() => setIsHelpOpen(false)}
        walkthroughActive={walkthroughActive}
        onStartWalkthrough={() => {
          setIsHelpOpen(false);
          // Resume an active walkthrough; start a new one otherwise.
          if (!walkthroughActive) useWalkthroughStore.getState().start();
        }}
      />
      <SettingsModal
        isOpen={isSettingsOpen}
        initialSection={settingsSection}
        onClose={closeSettings}
      />
      <PinnedParameters basketItems={basketItems} />
      <BugReportModal isOpen={isBugReportOpen} onClose={() => setIsBugReportOpen(false)} />
      <UpdateDialog />
      <Walkthrough />
    </>
  );
};

// The provider wraps the content so the basket can raise toasts too.
const App: React.FC = () => (
  <ToastProvider>
    <AppContent />
  </ToastProvider>
);

export default App;
