import { useRef, useState } from "react";
import { DraggableCore, type DraggableEvent } from "react-draggable";
import { ArrowDown, ArrowUp, Eye, EyeOff, GripVertical } from "lucide-react";

import { FILTER_DEFINITIONS, filterTitle, filtersFor } from "./Plots/filterDefinitions";
import { filterLayout, hiddenToStore, orderToStore } from "../utils/filterLayout";
import { moveItem } from "../utils/moveItem";
import type { FilterListSettings as ListSettings } from "../settings/userSettings";
import Tooltip from "./Tooltip";

type Props = {
  type: "heatmap" | "line";
  settings: ListSettings;
  onChange: (next: ListSettings) => void;
};

const pointerY = (event: DraggableEvent): number =>
  "touches" in event ? (event.touches[0] ?? event.changedTouches[0]).clientY : event.clientY;

type DropTarget = { key: string; side: "before" | "after" };

/** Configure which filters appear for a plot type and their order. */
const FilterListSettings = ({ type, settings, onChange }: Props) => {
  const available = filtersFor(type);
  const { order, hidden } = filterLayout(available, settings);
  const nodes = useRef(new Map<string, HTMLLIElement>());
  const drag = useRef<{ key: string; startY: number } | null>(null);
  const dropRef = useRef<DropTarget | null>(null);
  const [draggingKey, setDraggingKey] = useState<string | null>(null);
  const [dropTarget, setDropTarget] = useState<DropTarget | null>(null);

  const reorder = (next: string[]) =>
    onChange({ ...settings, order: orderToStore(available, next) });
  const setHidden = (key: string, hide: boolean) =>
    onChange({ ...settings, hidden: hiddenToStore(settings, key, hide) });

  const handleDrag = (event: DraggableEvent) => {
    const current = drag.current;
    if (!current) return;
    const y = pointerY(event);
    const node = nodes.current.get(current.key);
    if (node) node.style.transform = `translateY(${y - current.startY}px)`;
    let target = dropRef.current;
    for (const [key, row] of nodes.current) {
      if (key === current.key) continue;
      const box = row.getBoundingClientRect();
      if (y >= box.top && y <= box.bottom) {
        target = { key, side: y < box.top + box.height / 2 ? "before" : "after" };
        break;
      }
    }
    if (target?.key !== dropRef.current?.key || target?.side !== dropRef.current?.side) {
      dropRef.current = target;
      setDropTarget(target);
    }
  };

  const handleDragStop = () => {
    const current = drag.current;
    const target = dropRef.current;
    if (current) {
      const node = nodes.current.get(current.key);
      if (node) node.style.transform = "";
    }
    drag.current = null;
    dropRef.current = null;
    setDraggingKey(null);
    setDropTarget(null);
    if (!current || !target) return;
    const rest = order.filter((key) => key !== current.key);
    const at = rest.indexOf(target.key) + (target.side === "after" ? 1 : 0);
    const next = [...rest.slice(0, at), current.key, ...rest.slice(at)];
    if (next.join() !== order.join()) reorder(next);
  };

  const shownCount = order.length - hidden.size;

  return (
    <section aria-label={`${type === "heatmap" ? "HeatMap" : "LinePlot"} filters`}>
      <p className="mb-2 text-xs text-gray-500">
        {shownCount} of {order.length} shown. Drag a filter or use the arrows to move it.
      </p>
      <ol className="space-y-1">
        {order.map((key, index) => {
          const isHidden = hidden.has(key);
          const name = FILTER_DEFINITIONS[key]?.name ?? key;
          const Icon = FILTER_DEFINITIONS[key]?.icon;
          const dropSide = dropTarget?.key === key ? dropTarget.side : null;
          return (
            <Row
              key={key}
              registerNode={(node) => {
                if (node) nodes.current.set(key, node);
                else nodes.current.delete(key);
              }}
              dragging={draggingKey === key}
              onDragStart={(event) => {
                drag.current = { key, startY: pointerY(event) };
                dropRef.current = null;
                setDraggingKey(key);
                setDropTarget(null);
              }}
              onDrag={handleDrag}
              onDragStop={handleDragStop}
            >
              {dropSide && (
                <div
                  aria-hidden
                  className={`pointer-events-none absolute right-0 left-0 h-0.5 rounded bg-blue-500 ${
                    dropSide === "before" ? "-top-0.5" : "-bottom-0.5"
                  }`}
                />
              )}
              <span className="shrink-0 text-gray-400" aria-hidden>
                <GripVertical size={14} />
              </span>
              {Icon && (
                <Icon
                  size={16}
                  className={`shrink-0 ${isHidden ? "text-gray-300" : "text-gray-500"}`}
                />
              )}
              <span
                className={`min-w-0 flex-1 truncate ${isHidden ? "text-gray-400" : "text-gray-700"}`}
              >
                {filterTitle(key)}
              </span>
              <span className="flex shrink-0 items-center gap-0.5" data-no-drag>
                <Tooltip
                  content={isHidden ? `Show ${name}` : `Hide ${name}`}
                  position="top"
                  className="!inline-flex"
                >
                  <button
                    type="button"
                    role="switch"
                    aria-checked={!isHidden}
                    aria-label={`Show ${name}`}
                    onClick={() => setHidden(key, !isHidden)}
                    className={`qimchi-dark-hover-plain rounded p-1 hover:bg-gray-200 ${
                      isHidden ? "text-gray-400" : "text-blue-600"
                    }`}
                  >
                    {isHidden ? <EyeOff size={15} /> : <Eye size={15} />}
                  </button>
                </Tooltip>
                <Tooltip content={`Move ${name} up`} position="top" className="!inline-flex">
                  <button
                    type="button"
                    aria-label={`Move ${name} up`}
                    disabled={index === 0}
                    onClick={() => reorder(moveItem(order, index, index - 1))}
                    className="qimchi-dark-hover-plain rounded p-1 text-gray-400 hover:bg-gray-200 hover:text-gray-700 disabled:opacity-30"
                  >
                    <ArrowUp size={14} />
                  </button>
                </Tooltip>
                <Tooltip content={`Move ${name} down`} position="top" className="!inline-flex">
                  <button
                    type="button"
                    aria-label={`Move ${name} down`}
                    disabled={index === order.length - 1}
                    onClick={() => reorder(moveItem(order, index, index + 1))}
                    className="qimchi-dark-hover-plain rounded p-1 text-gray-400 hover:bg-gray-200 hover:text-gray-700 disabled:opacity-30"
                  >
                    <ArrowDown size={14} />
                  </button>
                </Tooltip>
              </span>
            </Row>
          );
        })}
      </ol>
    </section>
  );
};

type RowProps = {
  children: React.ReactNode;
  dragging: boolean;
  registerNode: (node: HTMLLIElement | null) => void;
  onDragStart: (event: DraggableEvent) => void;
  onDrag: (event: DraggableEvent) => void;
  onDragStop: () => void;
};

const Row = ({ children, dragging, registerNode, onDragStart, onDrag, onDragStop }: RowProps) => {
  const nodeRef = useRef<HTMLLIElement | null>(null);
  return (
    <DraggableCore
      nodeRef={nodeRef as React.RefObject<HTMLElement>}
      cancel="[data-no-drag]"
      onStart={(event) => onDragStart(event)}
      onDrag={(event) => onDrag(event)}
      onStop={() => onDragStop()}
    >
      <li
        ref={(node) => {
          nodeRef.current = node;
          registerNode(node);
        }}
        className={`relative flex cursor-grab touch-none select-none items-center gap-2 rounded border px-2 py-1 text-sm ${
          dragging
            ? "z-10 cursor-grabbing border-blue-400 bg-blue-50 opacity-90 shadow-lg dark:bg-[#223244]"
            : "border-gray-200 bg-gray-50 dark:border-[#3e4451] dark:bg-[#21252b]"
        }`}
      >
        {children}
      </li>
    </DraggableCore>
  );
};

export default FilterListSettings;
