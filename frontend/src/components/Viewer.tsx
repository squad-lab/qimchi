import axios from "axios";
import { PROD_BACKEND_URL } from "../config";
import {
  useState,
  useEffect,
  useRef,
  useCallback,
  useMemo,
  type Dispatch,
  type SetStateAction,
} from "react";
import { Panel } from "react-resizable-panels";
import { PLOT_PANEL_KINDS, usePlotPanelStore } from "../stores/plotPanelStore";
import {
  ChartScatter,
  CopyPlus,
  Download,
  Bookmark,
  ImageDown,
  Loader2,
  Radio,
  RulerDimensionLine,
  Trash2,
  Upload,
} from "lucide-react";
import RecentlyClosed from "./RecentlyClosed";
import { closedPlotLabel, useClosedPlotsStore, type ClosedPlot } from "../stores/closedPlotsStore";

// Local imports
import Basket, { BasketFieldSelection, BasketItem } from "./Basket";
import type { BasketSelection } from "../utils/basketSelection";
import { TreeNode } from "./treeUtils";
import type { AttrData, PlotConfiguration } from "./interfaces";
import { axisCombinations, missingAxesMessage } from "../utils/composerAxes";
import PlotComposer, {
  ComposerSelectionSnapshot,
  PlotComposerHandle,
  PlotField,
} from "./PlotComposer";
import PlotContainer from "./PlotContainer";
import { usePlotCollection } from "../hooks/usePlotCollection";
import { readSessionValue, SESSION_KEYS, writeSessionValue } from "../utils/sessionRestore";
import { collectPlotExports, exportManyPlotImages } from "../services/exportAPI";
import { usePlotStore } from "../stores/plotStore";
import { useSidebarStore } from "../stores/sidebarStore";
import SectionRibbon, { ribbonButtonClass } from "./SectionRibbon";
import { useToast } from "../hooks/useToast";
import Tooltip from "./Tooltip";
import RibbonFlyout from "./Plots/RibbonFlyout";
import {
  generateAutoPlotConfigs,
  replicatePlots,
  selectReplicationSources,
} from "../utils/autoPlot";
import { isEditableTarget, useGlobalShortcutsInit, useShortcut } from "../hooks/useGlobalShortcuts";
import {
  computeSharedFields,
  getEligibleDatasetsForComposer,
  getSelectedDatasets,
  isComposerCompatibleWithDataset,
} from "../utils/datasetFieldSelectors";
import { isDatasetPath, isMemoryPath } from "../utils/datasetPaths";
import { downloadMessage, finishArchiveDownload } from "../utils/download";
import { useSettingsStore } from "../stores/settingsStore";
import {
  PLOT_WIDTHS,
  appearanceDefaultsFor,
  type PlotWidthPercent,
} from "../settings/userSettings";
import {
  buildPlotSetup,
  composerAxesFor,
  planPlotSetup,
  type PlannedPlot,
  type ReadPlotSetupResult,
  type SavedPlot,
} from "../utils/plotSetup";
import PlotSetupDialog, { type PlotSetupDialogMode } from "./PlotSetupDialog";
import ConfirmManyPlots, { CONFIRM_PLOT_COUNT, type ManyPlotsRequest } from "./ConfirmManyPlots";
import { useWalkthroughStore } from "../walkthrough/walkthroughStore";

interface ViewerProps {
  defaultWidth?: number; // In percentage (0-100)
  onSelectNode: (node: TreeNode) => void;
  basketItems: BasketItem[];
  basketSelection: BasketSelection;
  onBasketSelectionChange: Dispatch<SetStateAction<BasketSelection>>;
  onRemoveBasketItem: (id: string) => void;
  onClearBasket: () => void;
  onAddToBasket: (item: BasketItem) => boolean;
  selectedNode?: TreeNode | null;
  loadingAttributes: Set<string>;
  onStartLoadingAttributes: (itemId: string) => void;
  onUpdateBasketItemAttributes: (itemId: string, attributes: AttrData) => void;
  onOpenNotesItem?: (item: BasketItem) => void;
}

const Viewer = ({
  defaultWidth = 80,
  basketItems,
  basketSelection,
  onBasketSelectionChange,
  onRemoveBasketItem,
  onClearBasket,
  onAddToBasket,
  loadingAttributes,
  onStartLoadingAttributes,
  onUpdateBasketItemAttributes,
  onOpenNotesItem,
}: ViewerProps) => {
  const {
    plotConfigs,
    addPlot,
    addPlots,
    removePlot,
    restorePlots,
    movePlot,
    setPlotPinned,
    clearPlots,
    updatePlotDataSource,
  } = usePlotCollection();
  const { getPlotState } = usePlotStore();

  const plotConfigsRef = useRef(plotConfigs);
  plotConfigsRef.current = plotConfigs;
  const registerWalkthrough = useWalkthroughStore((state) => state.registerBridge);
  useEffect(
    () =>
      registerWalkthrough({
        plots: () => plotConfigsRef.current,
        addPlot,
        removePlot,
        clearPlots,
        clearComposer: () => composerActionRef.current?.clearComposer(),
      }),
    [registerWalkthrough, addPlot, removePlot, clearPlots],
  );
  const {
    sidebarCollapsed,
    metadataCollapsed,
    notesCollapsed,
    setSidebarCollapsed,
    setMetadataCollapsed,
    setNotesCollapsed,
  } = useSidebarStore();
  const { showToast } = useToast();
  // The width and squarify buttons edit the saved settings; per-plot widths
  // are for this session only.
  const plotWidthPercent = useSettingsStore((state) => state.settings.general.plotWidth);
  const isSquareModeGlobal = useSettingsStore((state) => state.settings.plots.squarify);
  const recreateCustomPlots = useSettingsStore((state) => state.settings.plots.recreateCustomPlots);
  // Preserve hidden plot state while displaying only live or pinned plots.
  const liveOnlyPlots = useSidebarStore((state) => state.liveOnlyPlots);
  const setLiveOnlyPlots = useSidebarStore((state) => state.setLiveOnlyPlots);
  const plottingBehaviour = useSettingsStore((state) => state.settings.plots.plottingBehaviour);
  const setPlotWidthPercent = (percent: number) => {
    if (PLOT_WIDTHS.includes(percent as PlotWidthPercent)) {
      useSettingsStore.getState().update(["general", "plotWidth"], percent);
    }
  };
  const [perPlotWidthMap, setPerPlotWidthMap] = useState<Record<string, number>>(() =>
    readSessionValue<Record<string, number>>(SESSION_KEYS.plotWidths, {}),
  );
  useEffect(() => writeSessionValue(SESSION_KEYS.plotWidths, perPlotWidthMap), [perPlotWidthMap]);
  const perPlotWidthMapRef = useRef(perPlotWidthMap);
  perPlotWidthMapRef.current = perPlotWidthMap;
  // Closed-plot history retains widths; remove them from the active map.
  useEffect(() => {
    const open = new Set(plotConfigs.map((plot) => plot.id));
    setPerPlotWidthMap((prev) => {
      const stale = Object.keys(prev).filter((id) => !open.has(id));
      if (stale.length === 0) return prev;
      const next = { ...prev };
      for (const id of stale) delete next[id];
      return next;
    });
  }, [plotConfigs]);
  const [selectedPlotId, setSelectedPlotId] = useState<string | null>(null);
  const [viewerHeight, setViewerHeight] = useState<string>("calc(100vh - 200px)");

  const basketRef = useRef<HTMLDivElement>(null);
  const composerRef = useRef<HTMLDivElement>(null);
  const containerRef = useRef<HTMLDivElement>(null);
  const composerActionRef = useRef<PlotComposerHandle | null>(null);
  const previousBasketItems = useRef<BasketItem[]>([]);
  // Read the latest setting without retriggering the auto-plot effect.
  const recreateCustomPlotsRef = useRef(recreateCustomPlots);
  recreateCustomPlotsRef.current = recreateCustomPlots;

  // Restored measurements already have restored plots.
  const [restoredBasketIds] = useState(
    () => new Set(readSessionValue<BasketItem[]>(SESSION_KEYS.basket, []).map((item) => item.id)),
  );
  const processedAutoPlotItems = useRef<Set<string>>(restoredBasketIds);
  const previousSelectionKeyRef = useRef<string>("");

  // Monitor basket changes for dataset cycling
  useEffect(() => {
    const datasetItems = basketItems.filter(
      (item) => item.type === "file" && isDatasetPath(item.path),
    );
    const prevDatasetItems = previousBasketItems.current.filter(
      (item) => item.type === "file" && isDatasetPath(item.path),
    );

    const buildMemoryPath = (item: BasketItem): string | null => {
      const baseName = item.name?.replace(/\.(zarr|nc|h5|hdf5|csv|txt|dat)$/i, "");
      if (!baseName) {
        return null;
      }
      return `memory://${baseName}`;
    };

    let nextPreviousItems: BasketItem[] = basketItems;

    // Check if we have exactly one dataset item and it's different from before
    if (
      datasetItems.length === 1 &&
      prevDatasetItems.length === 1 &&
      datasetItems[0].path !== prevDatasetItems[0].path &&
      plotConfigs.length > 0
    ) {
      // This indicates a dataset cycle - update all plot data sources
      const prevItem = prevDatasetItems[0];
      const newItem = datasetItems[0];

      let preferredPath = newItem.path;

      const newIsMemory = isMemoryPath(preferredPath);
      const prevIsMemory = isMemoryPath(prevItem.path);
      const sameDataset = prevItem.name === newItem.name;
      const isLiveDataset = newItem.tags?.includes("live");
      const isDiskFallback = newItem.tags?.includes("disk-fallback");

      if (!newIsMemory) {
        if (sameDataset && prevIsMemory) {
          // Preserve the existing live-memory path.
          preferredPath = prevItem.path;
        } else if (isDatasetPath(newItem.path) && isLiveDataset && !isDiskFallback) {
          // Prefer live memory while the dataset is still available there.
          const memoryPath = buildMemoryPath(newItem);
          if (memoryPath) {
            preferredPath = memoryPath;
          }
        }
      }

      const preferMemory = isMemoryPath(preferredPath) || isMemoryPath(prevItem.path);

      updatePlotDataSource(preferredPath, {
        preferMemory,
        // Lets a pinned plot's follower inherit its applied filters (those
        // live in plotStore, keyed by plot id, so they cannot be cloned).
        getFilters: (plotId) => getPlotState(plotId)?.applied_filters,
        getPresetId: (plotId) => getPlotState(plotId)?.filter_preset_id,
      });
      console.log(`Updated ${plotConfigs.length} plots with new dataset: ${preferredPath}`);

      // Track the applied path to prevent path oscillation.
      nextPreviousItems = basketItems.map((item) =>
        item.id === newItem.id ? { ...item, path: preferredPath } : item,
      );
    }

    // Update the reference for next comparison
    previousBasketItems.current = nextPreviousItems;
  }, [basketItems, getPlotState, plotConfigs.length, updatePlotDataSource]);

  // Auto-create default plots when new items with attributes are added to basket
  useEffect(() => {
    basketItems.forEach((item) => {
      // Skip if already processed
      if (processedAutoPlotItems.current.has(item.id)) {
        return;
      }

      // Skip if item doesn't have attributes yet (still loading)
      if (!item.attributes || loadingAttributes.has(item.id)) {
        return;
      }

      // Skip auto-plotting if there are existing plots AND this specific item already has plots
      // Check if any existing plot uses this item's path (either directly or via memory://)
      if (plotConfigs.length > 0) {
        const itemBaseName = item.name?.replace(/\.(zarr|nc|h5|hdf5|csv|txt|dat)$/i, "");
        const itemMemoryPath =
          isDatasetPath(item.path) && itemBaseName ? `memory://${itemBaseName}` : null;

        const hasExistingPlots = plotConfigs.some((config) => {
          return config.fpath === item.path || (itemMemoryPath && config.fpath === itemMemoryPath);
        });

        if (hasExistingPlots) {
          // Still mark as processed to avoid future attempts
          processedAutoPlotItems.current.add(item.id);
          return;
        }

        processedAutoPlotItems.current.add(item.id);

        // Replicate the current view onto the new measurement by plot shape.
        const replicationSources = selectReplicationSources(
          plotConfigs,
          (plotId) => getPlotState(plotId)?.applied_filters,
          recreateCustomPlotsRef.current,
          (plotId) => getPlotState(plotId)?.filter_preset_id,
        );

        const replicated = replicatePlots(item, replicationSources, {
          includeCustom: recreateCustomPlotsRef.current,
        });

        if (replicated.plotConfigs.length > 0) {
          addPlots(replicated.plotConfigs);
          const skipMsg = replicated.skipped.length
            ? ` (skipped ${replicated.skipped.join("; ")})`
            : "";
          showToast(`Recreated ${replicated.plotConfigs.length} plot(s)${skipMsg}`, "success");
          return;
        }

        // None of the Viewer's plots fit this measurement's variables, so
        // fall back to its default plots, with the filters of a plot of the
        // same type.
        if (plottingBehaviour === "none") return;

        const heatmapFilters = plotConfigs
          .filter((config) => config.plotType === "HeatMap")
          .map((config) => getPlotState(config.id)?.applied_filters)
          .find((filters) => filters && filters.length > 0);

        const lineplotFilters = plotConfigs
          .filter((config) => config.plotType === "LinePlot")
          .map((config) => getPlotState(config.id)?.applied_filters)
          .find((filters) => filters && filters.length > 0);

        const result = generateAutoPlotConfigs(
          item,
          heatmapFilters,
          lineplotFilters,
          plottingBehaviour,
        );

        if (result.success && result.plotConfigs.length > 0) {
          addPlots(result.plotConfigs);
          const filterMsg =
            (heatmapFilters?.length ?? 0) > 0 || (lineplotFilters?.length ?? 0) > 0
              ? " with copied filters"
              : "";
          showToast(result.message + filterMsg, "success");
        } else if (
          !result.message.includes("not a valid measurement") &&
          !result.message.includes("no independents or dependents")
        ) {
          // Only show error if there were actual issues (not just non-qualifying items)
          showToast(result.message, "error");
        }
      } else {
        // No existing plots - mark as processed
        processedAutoPlotItems.current.add(item.id);
        if (plottingBehaviour === "none") return;

        // Generate auto-plot configs without copied filters (first dataset)
        const result = generateAutoPlotConfigs(item, undefined, undefined, plottingBehaviour);

        if (result.success && result.plotConfigs.length > 0) {
          // Add each generated plot config to the viewer
          addPlots(result.plotConfigs);
          showToast(result.message, "success");
        } else {
          // Only show error if there were actual issues (not just non-qualifying items)
          if (
            !result.message.includes("not a valid measurement") &&
            !result.message.includes("no independents or dependents")
          ) {
            showToast(result.message, "error");
          }
        }
      }
    });
  }, [
    basketItems,
    loadingAttributes,
    addPlots,
    showToast,
    plotConfigs,
    getPlotState,
    plottingBehaviour,
  ]);

  // Calculate dynamic height based on actual rendered heights
  const updateViewerHeight = () => {
    if (basketRef.current && composerRef.current && containerRef.current) {
      const basketHeight = basketRef.current.offsetHeight;
      const composerHeight = composerRef.current.offsetHeight;
      const containerPadding = 16; // p-2 = 8px top + 8px bottom = 16px
      const gap = 16; // gap-2 = 8px * 2 = 16px (two gaps: basket-composer, composer-viewer)
      const totalUsedHeight = basketHeight + composerHeight + containerPadding + gap;

      setViewerHeight(`calc(100vh - ${totalUsedHeight}px)`);
    }
  };

  // Update height when basket items change or components mount/unmount
  useEffect(() => {
    updateViewerHeight();

    // Use ResizeObserver to detect height changes in basket and composer
    const resizeObserver = new ResizeObserver(() => {
      updateViewerHeight();
    });

    if (basketRef.current) {
      resizeObserver.observe(basketRef.current);
    }
    if (composerRef.current) {
      resizeObserver.observe(composerRef.current);
    }

    return () => {
      resizeObserver.disconnect();
    };
  }, [basketItems.length]); // Re-run when basket items change

  // Listen for global plot size preset events from PlotWrapper
  useEffect(() => {
    const handler = (e: Event) => {
      try {
        const ce = e as CustomEvent<{ id: string | null; percent: number }>;
        const payload = ce.detail;
        const pct = Number(payload?.percent);
        const id = payload?.id;
        if (id && !Number.isNaN(pct) && pct > 0 && pct <= 100) {
          // set per-plot override
          setPerPlotWidthMap((prev) => ({ ...prev, [id]: pct }));
        } else if (!id && !Number.isNaN(pct) && pct > 0 && pct <= 100) {
          // global override
          setPlotWidthPercent(pct);
          // clear per-plot overrides when global set without id
          setPerPlotWidthMap({});
        }
      } catch {
        // ignore
      }
    };
    window.addEventListener("plot-size-preset", handler as EventListener);
    return () => window.removeEventListener("plot-size-preset", handler as EventListener);
  }, []);

  // Keep processedAutoPlotItems in sync: remove IDs for items no longer in the basket
  useEffect(() => {
    const currentIds = new Set(basketItems.map((it) => it.id));
    // Remove any processed IDs that are no longer present
    processedAutoPlotItems.current.forEach((id) => {
      if (!currentIds.has(id)) {
        processedAutoPlotItems.current.delete(id);
      }
    });
  }, [basketItems]);

  const selectedDatasetIds = useMemo(() => new Set(basketSelection.ids), [basketSelection.ids]);

  const effectiveSelectedPlotId = useMemo(() => {
    if (plotConfigs.length === 0) {
      return null;
    }

    if (selectedPlotId && plotConfigs.some((p) => p.id === selectedPlotId)) {
      return selectedPlotId;
    }

    return plotConfigs[0].id;
  }, [plotConfigs, selectedPlotId]);

  // The Appearance and Filters panels follow the selected plot
  const panelsFollowRef = useRef(effectiveSelectedPlotId);
  useEffect(() => {
    if (panelsFollowRef.current === effectiveSelectedPlotId) return;
    panelsFollowRef.current = effectiveSelectedPlotId;
    const { open, orphaned, openPanel, closePanel } = usePlotPanelStore.getState();
    for (const kind of PLOT_PANEL_KINDS) {
      if (!effectiveSelectedPlotId) {
        // The last plot was closed, so the panel goes with it.
        if (orphaned[kind]) closePanel(kind);
      } else if ((open[kind] || orphaned[kind]) && open[kind] !== effectiveSelectedPlotId) {
        // A panel whose plot was closed moves to the plot selected in its place.
        openPanel(kind, effectiveSelectedPlotId);
      }
    }
  }, [effectiveSelectedPlotId]);
  useEffect(
    () =>
      usePlotPanelStore.subscribe((state, previous) => {
        for (const kind of PLOT_PANEL_KINDS) {
          const id = state.open[kind];
          if (id && id !== previous.open[kind]) setSelectedPlotId(id);
        }
      }),
    [],
  );

  const dispatchSelectedPlotShortcut = useCallback(
    (
      action:
        | "enter-linecut"
        | "open-filters"
        | "open-appearance"
        | "toggle-maximize"
        | "toggle-bgcorr"
        | "swap-axes"
        | "toggle-color-histogram"
        | "reset-plot"
        | "send-to-notes"
        | "export-images",
    ) => {
      if (!effectiveSelectedPlotId) return;
      try {
        window.dispatchEvent(
          new CustomEvent("plot-shortcut-action", {
            detail: { id: effectiveSelectedPlotId, action },
          }),
        );
      } catch {
        // ignore dispatch failures
      }
    },
    [effectiveSelectedPlotId],
  );

  // Limit Composer dependents to those defined over its selected axes.
  const shownPlotConfigs = useMemo(
    () =>
      liveOnlyPlots
        ? plotConfigs.filter((config) => config.pinned || config.source === "memory")
        : plotConfigs,
    [liveOnlyPlots, plotConfigs],
  );
  const hiddenPlotCount = plotConfigs.length - shownPlotConfigs.length;

  const [exportingAll, setExportingAll] = useState(false);
  const handleExportAll = async () => {
    const plots = collectPlotExports(shownPlotConfigs.map((plot) => plot.id));
    if (plots.length === 0) {
      showToast("There are no drawn plots to export yet.", "warning");
      return;
    }
    setExportingAll(true);
    showToast(
      `Exporting ${plots.length} plot${plots.length === 1 ? "" : "s"}. This may take a moment.`,
      "info",
    );
    try {
      const outcome = await exportManyPlotImages(plots);
      const where = outcome.savedTo
        ? `Saved to ${outcome.savedTo}`
        : `Downloaded ${outcome.filename}`;
      const failures = outcome.failures ?? [];
      if (failures.length > 0) {
        showToast(
          `${where}, but ${failures.length} plot${failures.length === 1 ? "" : "s"} could not be exported: ${failures.join("; ")}`,
          "warning",
          8000,
        );
      } else {
        showToast(where, "success");
      }
    } catch (error: any) {
      console.error("Export of all plots failed:", error);
      showToast(
        error.response?.data?.message || error.message || "Failed to export the plots",
        "error",
      );
    } finally {
      setExportingAll(false);
    }
  };

  const [plotSetupDialog, setPlotSetupDialog] = useState<PlotSetupDialogMode | null>(null);
  const [manyPlots, setManyPlots] = useState<ManyPlotsRequest | null>(null);
  const closeManyPlots = useCallback(() => setManyPlots(null), []);
  const closePlotSetupDialog = useCallback(() => setPlotSetupDialog(null), []);
  const appearanceDefaultsForPlot = (plotType: "LinePlot" | "HeatMap") =>
    appearanceDefaultsFor(
      useSettingsStore.getState().settings,
      plotType === "HeatMap" ? "heatmap" : "line",
    );
  const plotSetupTargets = () =>
    getSelectedDatasets(basketItems, selectedDatasetIds).filter(
      (item) => item.type === "file" && isDatasetPath(item.path),
    );

  const buildCurrentPlotSetup = (name: string) =>
    buildPlotSetup(
      shownPlotConfigs,
      (plotId) => usePlotStore.getState().plotStates[plotId],
      (plotId) => perPlotWidthMapRef.current[plotId],
      appearanceDefaultsForPlot,
      name,
    );

  const plotSetupBlockedReason =
    plotSetupTargets().length === 0
      ? "Add the measurements the plots should be drawn for to the Basket and select them, then load the setup."
      : null;

  // Restore Composer axes only when one selection can reproduce all plots.
  const fillComposerFromSetup = (plots: SavedPlot[], dataset?: BasketItem) => {
    const axes = composerAxesFor(plots);
    if (!axes || !dataset) return;
    const field = (name: string, type: PlotField["type"]): PlotField => ({
      id: `${dataset.id}-${name}`,
      source: dataset.path,
      name,
      type,
    });
    const axisField = (name: string) =>
      field(name, dataset.attributes?.independents?.includes(name) ? "independent" : "dependent");
    const heatmap = axes.plotType === "HeatMap";
    composerActionRef.current?.fillComposer(
      axes.plotType,
      axes.x.map(axisField),
      axes.y.map((name) => (heatmap ? axisField(name) : field(name, "dependent"))),
      axes.z.map((name) => field(name, "dependent")),
    );
  };

  const applyPlotSetup = (read: ReadPlotSetupResult, source: string): boolean => {
    if (!read.ok) {
      showToast(read.error, "error", 6000, "Viewer");
      return false;
    }
    const targets = plotSetupTargets();
    const { planned, skipped } = planPlotSetup(read.plots, targets, appearanceDefaultsForPlot);
    if (planned.length === 0) {
      showToast(
        `None of the plots in ${source} can be drawn for the selected measurements. They do not have the same variables.`,
        "error",
        8000,
        "Viewer",
      );
      return false;
    }

    const draw = () => drawPlotSetup(read, source, targets, planned, skipped);
    if (planned.length > CONFIRM_PLOT_COUNT) {
      setManyPlots({
        count: planned.length,
        reason: `Loading ${source}`,
        hint: "To draw fewer, select fewer measurements in the Basket, or load a setup with fewer plots.",
        draw,
      });
    } else {
      draw();
    }
    return true;
  };

  const drawPlotSetup = (
    read: Extract<ReadPlotSetupResult, { ok: true }>,
    source: string,
    targets: BasketItem[],
    planned: PlannedPlot[],
    skipped: string[],
  ) => {
    const added = addPlots(planned.map((plot) => plot.config));
    // Restore plot state before the plot mounts.
    const widths: Record<string, number> = {};
    added.forEach((config, index) => {
      const { state, width } = planned[index];
      if (Object.keys(state).length > 0) {
        usePlotStore.getState().restorePlotState(config.id, { ...state, id: config.id });
      }
      if (width !== undefined) widths[config.id] = width;
    });
    if (Object.keys(widths).length > 0) setPerPlotWidthMap((prev) => ({ ...prev, ...widths }));
    fillComposerFromSetup(
      read.plots,
      targets.find((item) => item.path === added[0].fpath),
    );

    const loaded = `Loaded ${added.length} plot${added.length === 1 ? "" : "s"} from ${source}.`;
    const notes: string[] = [];
    if (skipped.length > 0) {
      const listed = skipped.slice(0, 3).join("; ");
      const more = skipped.length > 3 ? ` and ${skipped.length - 3} more` : "";
      notes.push(
        `Skipped ${listed}${more}, because the measurement does not have those variables.`,
      );
    }
    if (read.unreadable > 0) {
      notes.push(
        `${read.unreadable} plot${read.unreadable === 1 ? " in the setup was" : "s in the setup were"} not readable.`,
      );
    }
    showToast(
      [loaded, ...notes].join(" "),
      notes.length ? "warning" : "success",
      notes.length ? 8000 : 4000,
      "Viewer",
    );
  };

  const [composerIndeps, setComposerIndeps] = useState<string[]>([]);
  const handleComposerSelectionChange = useCallback((snapshot: ComposerSelectionSnapshot) => {
    // Keep the previous array when the names are unchanged: this feeds a
    // memoised prop chain down to every basket card.
    setComposerIndeps((prev) =>
      prev.length === snapshot.indeps.length && prev.every((name, i) => name === snapshot.indeps[i])
        ? prev
        : snapshot.indeps,
    );
  }, []);

  const selectedDatasets = getSelectedDatasets(basketItems, selectedDatasetIds);
  const sharedFields = computeSharedFields(selectedDatasets);
  const enforceSharedGating =
    selectedDatasetIds.size > 1 && sharedFields.knownDatasetCount === selectedDatasetIds.size;

  // Also update on window resize
  useEffect(() => {
    const handleResize = () => updateViewerHeight();
    window.addEventListener("resize", handleResize);
    return () => window.removeEventListener("resize", handleResize);
  }, []);

  useGlobalShortcutsInit();

  useShortcut("heatmap", () => composerActionRef.current?.setComposerPlotType("HeatMap"));
  useShortcut("lineplot", () => composerActionRef.current?.setComposerPlotType("LinePlot"));
  useShortcut("plot", () => composerActionRef.current?.createPlotFromComposer());
  useShortcut("toggle-sidebar", () => setSidebarCollapsed(!sidebarCollapsed));
  useShortcut("toggle-metadata", () => setMetadataCollapsed(!metadataCollapsed));
  useShortcut("toggle-notes", () => setNotesCollapsed(!notesCollapsed));
  useShortcut("clear-composer", () => composerActionRef.current?.clearComposer());
  useShortcut("clear-basket", () => onClearBasket());
  useShortcut("clear-viewer", () => closeAllPlots());

  useShortcut("select-plot-1", () => setSelectedPlotId(plotConfigs[0]?.id ?? null));
  useShortcut("select-plot-2", () => setSelectedPlotId(plotConfigs[1]?.id ?? null));
  useShortcut("select-plot-3", () => setSelectedPlotId(plotConfigs[2]?.id ?? null));
  useShortcut("select-plot-4", () => setSelectedPlotId(plotConfigs[3]?.id ?? null));
  useShortcut("select-plot-5", () => setSelectedPlotId(plotConfigs[4]?.id ?? null));
  useShortcut("select-plot-6", () => setSelectedPlotId(plotConfigs[5]?.id ?? null));
  useShortcut("select-plot-7", () => setSelectedPlotId(plotConfigs[6]?.id ?? null));
  useShortcut("select-plot-8", () => setSelectedPlotId(plotConfigs[7]?.id ?? null));
  useShortcut("select-plot-9", () => setSelectedPlotId(plotConfigs[8]?.id ?? null));

  useShortcut("selected-enter-linecut", () => dispatchSelectedPlotShortcut("enter-linecut"));
  useShortcut("selected-open-filters", () => dispatchSelectedPlotShortcut("open-filters"));
  useShortcut("selected-open-appearance", () => dispatchSelectedPlotShortcut("open-appearance"));
  useShortcut("selected-toggle-maximize", () => dispatchSelectedPlotShortcut("toggle-maximize"));
  useShortcut("selected-toggle-bgcorr", () => dispatchSelectedPlotShortcut("toggle-bgcorr"));
  useShortcut("selected-swap-axes", () => dispatchSelectedPlotShortcut("swap-axes"));
  useShortcut("selected-toggle-color-histogram", () =>
    dispatchSelectedPlotShortcut("toggle-color-histogram"),
  );
  useShortcut("selected-reset-plot", () => dispatchSelectedPlotShortcut("reset-plot"));
  useShortcut("selected-send-to-notes", () => dispatchSelectedPlotShortcut("send-to-notes"));
  useShortcut("selected-export-images", () => dispatchSelectedPlotShortcut("export-images"));
  useShortcut("selected-remove-plot", () => {
    if (effectiveSelectedPlotId) {
      closePlot(effectiveSelectedPlotId);
      return;
    }

    showToast("No plot selected to remove.", "warning");
  });

  // Save user-closed plots for undo. App cleanup, such as the walkthrough,
  // bypasses this history.
  const snapshotPlots = (ids: string[]): ClosedPlot[] => {
    const configs = plotConfigsRef.current;
    const states = usePlotStore.getState().plotStates;
    const closedAt = Date.now();
    return ids.flatMap((id) => {
      const index = configs.findIndex((plot) => plot.id === id);
      if (index < 0) return [];
      const width = perPlotWidthMapRef.current[id];
      return [{ config: configs[index], index, state: states[id], width, closedAt }];
    });
  };

  const reopen = (plots: ClosedPlot[]) => {
    const open = new Set(plotConfigsRef.current.map((plot) => plot.id));
    const missing = plots.filter((plot) => !open.has(plot.config.id));
    if (missing.length === 0) return;
    // Restore saved state before mounting the plots.
    for (const { config, state } of missing) {
      usePlotStore.getState().restorePlotState(config.id, state);
    }
    const widths = missing.filter((plot) => plot.width !== undefined);
    if (widths.length) {
      setPerPlotWidthMap((prev) => ({
        ...prev,
        ...Object.fromEntries(widths.map((plot) => [plot.config.id, plot.width!])),
      }));
    }
    restorePlots(missing);
  };

  const reopenClosed = (actionId?: string) => {
    const action = useClosedPlotsStore.getState().take(actionId);
    if (action) reopen(action.plots);
  };

  const reopenPlot = (plotId: string) => {
    const plot = useClosedPlotsStore.getState().takePlot(plotId);
    if (plot) reopen([plot]);
  };

  const remember = (plots: ClosedPlot[], message: string) => {
    const actionId = useClosedPlotsStore.getState().record(plots);
    if (!actionId) return;
    showToast(message, "info", 6000, "Viewer", undefined, {
      label: "Undo",
      onClick: () => reopenClosed(actionId),
    });
  };

  const closePlot = (id: string) => {
    const closed = snapshotPlots([id]);
    removePlot(id);
    if (closed.length) remember(closed, `Closed ${closedPlotLabel(closed[0].config)}.`);
  };

  const closeAllPlots = () => {
    const closed = snapshotPlots(plotConfigsRef.current.map((plot) => plot.id));
    clearPlots();
    if (closed.length) {
      remember(closed, closed.length === 1 ? "Closed 1 plot." : `Closed ${closed.length} plots.`);
    }
  };

  const reopenClosedRef = useRef(reopenClosed);
  reopenClosedRef.current = reopenClosed;
  // Ctrl+Z/Cmd+Z undoes the latest close outside text fields and modal dialogs.
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (!(event.ctrlKey || event.metaKey) || event.altKey || event.shiftKey) return;
      if (event.key.toLowerCase() !== "z" || event.repeat || event.defaultPrevented) return;
      if (isEditableTarget(event.target)) return;
      if (document.querySelector('[aria-modal="true"]')) return;
      if (useClosedPlotsStore.getState().actions.length === 0) return;
      event.preventDefault();
      reopenClosedRef.current();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  const getSelectionContextLabel = () => {
    if (selectedDatasetIds.size === 0) {
      return "The Basket is empty";
    }

    if (selectedDatasetIds.size === 1) {
      return `Selected: ${selectedDatasets[0]?.name ?? "1 dataset"}`;
    }

    return `Selected: ${selectedDatasetIds.size} datasets`;
  };

  const handleAutofillComposerField = (field: BasketFieldSelection) => {
    const normalizedField: PlotField = {
      id: field.id,
      source: field.source,
      name: field.name,
      type: field.type,
    };
    composerActionRef.current?.autofillFromField(normalizedField);
  };

  const handleCreatePlot = (snapshot: ComposerSelectionSnapshot) => {
    if (!snapshot.hasRequiredAxes) {
      showToast(missingAxesMessage(snapshot), "warning");
      return;
    }

    if (selectedDatasetIds.size === 0) {
      showToast("Add a measurement to the Basket before plotting.", "warning");
      return;
    }

    const currentlySelected = getSelectedDatasets(basketItems, selectedDatasetIds);
    if (currentlySelected.length === 0) {
      showToast("No selected datasets are available for plotting.", "error");
      return;
    }

    const planned: Omit<PlotConfiguration, "id">[] = [];
    let skipped = false;
    axisCombinations(snapshot).forEach(({ indeps, deps }) => {
      const eligibility = getEligibleDatasetsForComposer(currentlySelected, {
        indeps,
        deps,
        plotType: snapshot.plotType,
      });
      if (eligibility.ineligible.length > 0 || eligibility.unknown.length > 0) skipped = true;

      eligibility.eligible.forEach((dataset) => {
        const sourceByPath: "memory" | "disk" = isMemoryPath(dataset.path) ? "memory" : "disk";
        planned.push({
          // Mark Composer plots for replication to measurements added later.
          origin: "custom",
          fpath: dataset.path,
          indeps,
          deps,
          plotType: snapshot.plotType,
          source: sourceByPath,
          preferredSource: sourceByPath,
        });
      });
    });

    if (planned.length === 0) {
      showToast("No selected datasets can be plotted with the current composer settings.", "error");
      return;
    }

    const draw = () => {
      planned.forEach((config) => addPlot(config));
      if (skipped) {
        showToast(
          "Some plots were skipped, because not every selected measurement has these fields or they cannot be plotted against each other.",
          "warning",
        );
      }
    };
    if (planned.length > CONFIRM_PLOT_COUNT) {
      setManyPlots({
        count: planned.length,
        reason: "The Composer",
        hint: "To draw fewer, select fewer measurements in the Basket or fewer fields in the Composer.",
        draw,
      });
    } else {
      draw();
    }
  };

  useEffect(() => {
    if (selectedDatasetIds.size !== 1) {
      previousSelectionKeyRef.current = Array.from(selectedDatasetIds).sort().join("|");
      return;
    }

    const selectionKey = Array.from(selectedDatasetIds).sort().join("|");
    if (selectionKey === previousSelectionKeyRef.current) {
      return;
    }
    previousSelectionKeyRef.current = selectionKey;

    const composer = composerActionRef.current;
    if (!composer || !composer.hasComposerSelections()) {
      return;
    }

    const snapshot = composer.getComposerSelectionNames();
    if (!snapshot.hasRequiredAxes) {
      return;
    }

    const selectedDataset = selectedDatasets[0];
    if (!selectedDataset) {
      return;
    }

    const compatibility = isComposerCompatibleWithDataset(
      { indeps: snapshot.indeps, deps: snapshot.deps, plotType: snapshot.plotType },
      selectedDataset.attributes,
    );

    if (compatibility === false) {
      showToast("Selected dataset does not match current composer fields.", "warning", 3000);
      composer.clearComposer();
    }
  }, [selectedDatasetIds, selectedDatasets, showToast]);

  const handleDownload = async (items: BasketItem[]) => {
    try {
      // console.log("Downloading items:", items);

      // Filter only dataset files
      const datasetItems = items.filter((item) => item.type === "file" && isDatasetPath(item.path));

      if (datasetItems.length === 0) {
        showToast("No dataset files to download", "warning");
        console.warn("No dataset files to download");
        return;
      }

      // Prepare paths for the API
      const paths = datasetItems.map((item) => ({ path: item.path }));

      // Call the backend download-selected endpoint
      const response = await axios.post(`${PROD_BACKEND_URL}/download-selected/`, paths, {
        responseType: "blob",
      });

      const result = finishArchiveDownload(
        response,
        `selected_datasets_${datasetItems.length}_files.zip`,
      );

      console.log("Download initiated successfully");
      const message = downloadMessage(result);
      if (message) showToast(message, "success");
    } catch {
      // console.error("Error downloading selected items:", error);
      showToast("Failed to download selected items", "error");
    }
  };

  const handleDropItem = async (item: BasketItem) => {
    // Attributes are only worth fetching for an item the basket accepted.
    if (onAddToBasket(item) && item.type === "file") {
      // Start loading state
      onStartLoadingAttributes(item.id);

      try {
        console.log("Loading attributes for dropped item:", item.path);
        const response = await axios.post(`${PROD_BACKEND_URL}/load-attrs/`, {
          path: item.path,
        });
        // console.log(
        //   "Attributes loaded for dropped item:",
        //   item.id,
        //   response.data,
        // );

        // Update the basket item with the loaded attributes (this also removes from loading state)
        onUpdateBasketItemAttributes(item.id, response.data);
      } catch {
        showToast("Failed to load file attributes", "error");
        // console.error("Error loading attributes for dropped item:", error);
        // Remove from loading state even if there's an error
        onUpdateBasketItemAttributes(item.id, {});
      }
    }
  };

  return (
    <Panel defaultSize={defaultWidth}>
      <div className="h-full flex flex-col bg-gray-100 border-r shadow-inner">
        <div ref={containerRef} className="flex flex-col h-full p-2 gap-2" data-tour="viewer">
          {/* Basket Component */}
          <div ref={basketRef} className="shrink-0" data-tour="basket">
            <Basket
              items={basketItems}
              selection={basketSelection}
              onSelectionChange={onBasketSelectionChange}
              onRemoveItem={onRemoveBasketItem}
              onClearAll={onClearBasket}
              onDownload={handleDownload}
              onDropItem={handleDropItem}
              externalLoadingAttributes={loadingAttributes}
              sharedFields={sharedFields}
              enforceSharedGating={enforceSharedGating}
              onAutofillComposerField={handleAutofillComposerField}
              onOpenNotesItem={onOpenNotesItem}
              composerIndeps={composerIndeps}
            />
          </div>

          {/* Plot Composer */}
          <div
            ref={composerRef}
            className="shrink-0 border border-gray-200 rounded-lg"
            data-tour="composer"
          >
            <PlotComposer
              ref={composerActionRef}
              onCreatePlot={handleCreatePlot}
              onSelectionChange={handleComposerSelectionChange}
              selectionContextLabel={getSelectionContextLabel()}
            />
          </div>

          {/* Main Content Area - Plots Viewer */}
          <div
            className="flex-1 bg-white rounded-lg border border-gray-300 flex items-stretch"
            style={{ maxHeight: viewerHeight }}
            data-tour="plots"
          >
            <div className="min-w-0 flex-1 overflow-y-auto overflow-x-hidden">
              {shownPlotConfigs.length > 0 ? (
                <div className="p-2">
                  <PlotContainer
                    plotConfigs={shownPlotConfigs}
                    onRemovePlot={closePlot}
                    onMovePlot={movePlot}
                    onSetPlotPinned={setPlotPinned}
                    onAddPlot={addPlot}
                    widthPercent={plotWidthPercent}
                    perPlotWidthMap={perPlotWidthMap}
                    selectedPlotId={effectiveSelectedPlotId}
                    onSelectPlot={setSelectedPlotId}
                    basketItems={basketItems}
                  />
                </div>
              ) : (
                <div className="h-full flex items-center justify-center text-gray-500 p-4">
                  <div className="text-center">
                    <ChartScatter size={48} className="mx-auto mb-2 opacity-50" />
                    <p>
                      {hiddenPlotCount > 0
                        ? "No live or pinned plots to display"
                        : "No plots to display"}
                    </p>
                    <p className="text-sm mt-1">
                      {hiddenPlotCount > 0
                        ? `${hiddenPlotCount} plot(s) hidden while showing live and pinned only`
                        : "Create a plot using the composer above"}
                    </p>
                  </div>
                </div>
              )}
            </div>
            <SectionRibbon label="Viewer" Icon={ChartScatter} count={plotConfigs.length}>
              {/* Live and pinned plots only */}
              <Tooltip
                content={
                  liveOnlyPlots
                    ? `Show all plots${hiddenPlotCount > 0 ? ` (${hiddenPlotCount} hidden)` : ""}`
                    : "Show only live and pinned plots"
                }
                position="left"
              >
                <button
                  onClick={() => setLiveOnlyPlots(!liveOnlyPlots)}
                  className={`flex h-7 w-7 items-center justify-center rounded transition-colors duration-150 ${
                    liveOnlyPlots
                      ? "animate-pulse bg-red-50 ring-2 ring-inset ring-red-400"
                      : "qimchi-dark-hover-plain hover:bg-gray-200"
                  }`}
                  aria-label={liveOnlyPlots ? "Show all plots" : "Show only live and pinned plots"}
                  aria-pressed={liveOnlyPlots}
                >
                  <Radio size={16} className={liveOnlyPlots ? "text-red-600" : "text-gray-600"} />
                </button>
              </Tooltip>

              {/* Plot replication mode */}
              <Tooltip
                content={
                  recreateCustomPlots
                    ? "New measurements recreate every plot"
                    : "New measurements get default plots only"
                }
                position="left"
              >
                <button
                  onClick={() =>
                    useSettingsStore
                      .getState()
                      .update(["plots", "recreateCustomPlots"], !recreateCustomPlots)
                  }
                  className={`flex h-7 w-7 items-center justify-center rounded transition-colors duration-150 ${
                    recreateCustomPlots ? "bg-blue-50" : "qimchi-dark-hover-plain hover:bg-gray-200"
                  }`}
                  aria-label={
                    recreateCustomPlots
                      ? "Recreate custom plots for new measurements"
                      : "Recreate default plots only for new measurements"
                  }
                  aria-pressed={recreateCustomPlots}
                >
                  <CopyPlus
                    size={16}
                    className={recreateCustomPlots ? "text-blue-600" : "text-gray-600"}
                  />
                </button>
              </Tooltip>

              {/* Squarify toggle - applies to all plots */}
              <Tooltip
                content={isSquareModeGlobal ? "Unsquarify all plots" : "Squarify all plots"}
                position="left"
              >
                <button
                  onClick={() =>
                    useSettingsStore.getState().update(["plots", "squarify"], !isSquareModeGlobal)
                  }
                  className={`flex h-7 w-7 items-center justify-center rounded transition-colors duration-150 ${
                    isSquareModeGlobal ? "bg-blue-50" : "qimchi-dark-hover-plain hover:bg-gray-200"
                  }`}
                  aria-label={isSquareModeGlobal ? "Unsquarify all" : "Squarify all"}
                >
                  <svg
                    className={`w-4 h-4 ${isSquareModeGlobal ? "text-blue-600" : "text-gray-600"}`}
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="1.5"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                  >
                    <rect x="3" y="3" width="18" height="18" rx="2" ry="2"></rect>
                    <rect x="8" y="8" width="8" height="8" rx="1" ry="1"></rect>
                  </svg>
                </button>
              </Tooltip>

              <RibbonFlyout
                label="Plot width"
                icon={<RulerDimensionLine size={16} className="text-gray-600" />}
              >
                {(close) =>
                  PLOT_WIDTHS.map((pct) => (
                    <button
                      key={pct}
                      type="button"
                      role="menuitemradio"
                      aria-checked={plotWidthPercent === pct}
                      onClick={() => {
                        setPlotWidthPercent(pct);
                        setPerPlotWidthMap({});
                        try {
                          window.dispatchEvent(
                            new CustomEvent("plot-size-preset", {
                              detail: { id: null, percent: pct },
                            }),
                          );
                        } catch {
                          /* ignore */
                        }
                        close();
                      }}
                      aria-label={`${pct}% width (all plots)`}
                      className={`rounded px-1.5 py-0.5 text-[0.6875rem] font-medium ${
                        plotWidthPercent === pct
                          ? "bg-blue-100 text-blue-700"
                          : "qimchi-dark-hover-plain text-gray-700 hover:bg-gray-100"
                      }`}
                    >
                      {pct}
                    </button>
                  ))
                }
              </RibbonFlyout>

              <Tooltip
                content={
                  exportingAll
                    ? "Exporting plots..."
                    : hiddenPlotCount > 0
                      ? "Export the shown plots as images"
                      : "Export all plots as images"
                }
                position="left"
              >
                <button
                  onClick={() => void handleExportAll()}
                  type="button"
                  disabled={exportingAll || shownPlotConfigs.length === 0}
                  aria-label="Export all plots"
                  className={`${ribbonButtonClass} disabled:cursor-not-allowed disabled:opacity-50`}
                >
                  {exportingAll ? (
                    <Loader2 size={16} className="animate-spin text-gray-600" aria-hidden="true" />
                  ) : (
                    <ImageDown size={16} className="text-gray-600" aria-hidden="true" />
                  )}
                </button>
              </Tooltip>

              <RibbonFlyout
                label="Plot setup"
                tooltip="Save or load a plot setup"
                icon={<Bookmark size={16} className="text-gray-600" />}
              >
                {(close) => (
                  <>
                    <Tooltip
                      content={
                        hiddenPlotCount > 0
                          ? "Save the shown plots' variables and settings to the library or a file"
                          : "Save the plots' variables and settings to the library or a file"
                      }
                      position="top"
                    >
                      <button
                        type="button"
                        role="menuitem"
                        disabled={shownPlotConfigs.length === 0}
                        onClick={() => {
                          close();
                          setPlotSetupDialog("save");
                        }}
                        className="qimchi-dark-hover-plain flex items-center gap-1 rounded px-1.5 py-1 hover:bg-gray-100 disabled:cursor-not-allowed disabled:opacity-50"
                        aria-label="Save plot setup"
                      >
                        <Upload size={16} className="text-gray-600" />
                        <span className="text-[0.6875rem] font-medium text-gray-700">Save</span>
                      </button>
                    </Tooltip>
                    <Tooltip
                      content="Draw a saved setup for the measurements selected in the Basket"
                      position="top"
                    >
                      <button
                        type="button"
                        role="menuitem"
                        onClick={() => {
                          close();
                          setPlotSetupDialog("load");
                        }}
                        className="qimchi-dark-hover-plain flex items-center gap-1 rounded px-1.5 py-1 hover:bg-gray-100"
                        aria-label="Load plot setup"
                      >
                        <Download size={16} className="text-gray-600" />
                        <span className="text-[0.6875rem] font-medium text-gray-700">Load</span>
                      </button>
                    </Tooltip>
                  </>
                )}
              </RibbonFlyout>
              <ConfirmManyPlots request={manyPlots} onClose={closeManyPlots} />
              <PlotSetupDialog
                mode={plotSetupDialog}
                onClose={closePlotSetupDialog}
                buildSetup={buildCurrentPlotSetup}
                onLoad={applyPlotSetup}
                loadBlockedReason={plotSetupBlockedReason}
                notify={(message, type) => showToast(message, type, 5000, "Viewer")}
              />

              <div className="h-px w-6 shrink-0 bg-gray-300" role="separator" />

              <RecentlyClosed onReopen={reopenPlot} />

              <Tooltip content="Clear All Plots (Alt+Shift+V)" position="left">
                <button
                  onClick={closeAllPlots}
                  type="button"
                  aria-label="Clear All Plots"
                  className={`${ribbonButtonClass} text-red-600`}
                >
                  <Trash2 size={16} aria-hidden="true" />
                </button>
              </Tooltip>
            </SectionRibbon>
          </div>
        </div>
      </div>
    </Panel>
  );
};

export default Viewer;
