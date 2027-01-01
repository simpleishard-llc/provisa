// Copyright (c) 2026 Kenneth Stott
// Canary: aa8acffe-0520-4265-a4ca-40e5109d562d
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A list with a detail panel on its right. The panel pushes the list narrower rather than covering
// it; its left edge resizes it (the mechanism Polly's panel uses, useResizableSize) and the width
// is kept per browser; it expands to the full width and back. Where the row is too narrow for a
// list and a panel side by side, the list gives way: the panel takes its place, with a way back.
//
// The panel's head is pinned: the title, then whatever the content puts in the actions slot
// (PanelActions), then expand and close, on one line that never wraps. The content scrolls
// beneath it.
//
// REQ-2277 rule 11: on a page given `onDeleted` in place of `onClose`, dismissing the panel (its
// button, Escape, the way back, the panel shortcut) collapses it to a thin edge bar instead of
// closing it. The selection and what the panel holds are kept; the bar names it, hovering the bar
// peeks the panel over the list, and a click, the shortcut or a row chosen in the list pins it
// back. Whether it was left collapsed is kept per panel (collapsibleState). Rule 9 stands: content
// of `null` (the list left the item out) still closes it.

import {
  Children,
  Fragment,
  isValidElement,
  useContext,
  useEffect,
  useMemo,
  useLayoutEffect,
  useRef,
  useState,
  type KeyboardEvent,
  type ReactElement,
  type ReactNode,
} from "react";
import { createPortal } from "react-dom";
import { ActionIcon, Button, Group, Title } from "@mantine/core";
import { ArrowLeft, Maximize2, Minimize2, PanelRightClose, PanelRightOpen, X } from "lucide-react";
import { useResizableSize } from "../../hooks/useResizableSize";
import { useTranslation } from "react-i18next";
import { ConfirmDialog } from "../ConfirmDialog";
import { OverflowRow } from "../OverflowRow";
import { EdgeBar } from "../collapsible/EdgeBar";
import { readCollapsibleStates, writeCollapsibleState } from "../collapsible/collapsibleState";
import { ShortcutActionIcon } from "../shortcut/ShortcutButton";
import {
  DeletingKeysContext,
  PanelActionsContext,
  PanelDeletingContext,
  PanelExpandedContext,
  PanelLockedContext,
  PanelNoticeContext,
  usePanelDeleting,
} from "./panelActions";
import { DetailOutOfList } from "./DetailOutOfList";
import { HEAD_ACTION_PX, PanelHeadStyle } from "./PanelHeadStyle";
import { SplitHandle } from "./SplitHandle";
import type { OutOfList } from "./useDetailParam";
import { PanelLeaveContext, usePanelLeave, type PanelLeave } from "./panelLeave";
import "./SplitPane.css";

/** The narrowest the panel is dragged, and the least room the list keeps beside it. */
const PANEL_MIN = 360;
const LIST_MIN = 280;
/** Below this width of the whole row the list and the panel no longer fit side by side. */
const SIDE_BY_SIDE_MIN = 900;
/** The room a peeked panel leaves the list beside the edge bar. */
const PEEK_LIST_MIN = 40;
/** The collapsible states' group the detail panels are kept under, one item per panel. */
const DETAIL_PANELS = "detail-panels";

export interface SplitPaneLabels {
  /** The panel's accessible name. */
  panel: string;
  resize: string;
  expand: string;
  restore: string;
  close: string;
  backToList: string;
}

/** A collapsing panel's labels: it has no close (REQ-2277 rule 11). */
export type EdgePanelLabels = Omit<SplitPaneLabels, "close">;

/**
 * How the panel is dismissed. `onClose`: it closes, and the page drops its selection -- the pages
 * not yet on rule 11 (listDetailLayoutGuard). `onDeleted`: it collapses to its edge bar; the page
 * is told only when the panel's item is deleted (PanelDelete), and closes it then.
 */
type Dismissal =
  | { onClose: () => void; onDeleted?: never; labels: SplitPaneLabels }
  | { onDeleted: () => void; onClose?: never; labels: EdgePanelLabels };

/**
 * The actions a PanelActions holds, one by one: what a page wraps them in to lay them out side by
 * side (a Fragment, a Group, a `panel-action-set` fieldset) is the head's row's job now, so it is
 * opened. Anything else is one action. Each key is its path, so two groups' actions never collide.
 */
function actionsOf(children: ReactNode, path = ""): { key: string; action: ReactElement }[] {
  return Children.toArray(children).flatMap((node, i) => {
    const key = `${path}/${isValidElement(node) && node.key !== null ? node.key : i}`;
    if (!isValidElement(node)) return [{ key, action: <span>{node}</span> }];
    const props = node.props as { children?: ReactNode; className?: string };
    const opened =
      node.type === Fragment ||
      node.type === Group ||
      (node.type === "fieldset" && props.className === "panel-action-set");
    return opened ? actionsOf(props.children, key) : [{ key, action: node }];
  });
}

/**
 * An action as the (...) menu draws it. An icon action is named in the head only by its tip, so
 * here its name stands beside it; a text action already reads as its name. A click on the name runs
 * the action. The name does not wrap the action: a form the action opens stands in the menu beside
 * it, and a click on that form's ground is not a click on the name.
 */
function MenuAction({ children }: { children: ReactNode }) {
  const ref = useRef<HTMLDivElement>(null);
  const control = () => ref.current?.querySelector<HTMLElement>("button, a, [role='button']");
  const [name, setName] = useState("");
  // Read after every render: the action's label changes with what it does (Power on, Power off).
  useLayoutEffect(() => {
    const read = () => {
      const own = control()?.textContent?.trim() ?? "";
      const named = own === "" ? (control()?.getAttribute("aria-label") ?? "") : "";
      if (named !== name) setName(named);
    };
    read();
  });
  return (
    <div ref={ref} className="panel-head-menu-action">
      {children}
      {name !== "" && (
        <span
          aria-hidden
          className="panel-head-menu-action__name"
          onClick={() => control()?.click()}
        >
          {name}
        </span>
      )}
    </div>
  );
}

/**
 * Puts its children in the pinned head of the panel it is rendered in. Outside a panel it renders
 * them where it stands, so a view that works under a list row works in a panel unchanged.
 *
 * In the head they are one row that never wraps (REQ-2277, amended 2026-12-19): the actions that
 * fit stand beside the title, the rest move from the end into a (...) More actions menu at the
 * row's end -- the page header's overflow (OverflowRow), not one of the head's own.
 */
export function PanelActions({ children }: { children: ReactNode }) {
  const slot = useContext(PanelActionsContext);
  const locked = useContext(PanelLockedContext);
  if (slot === undefined) return <PanelHeadStyle>{children}</PanelHeadStyle>;
  // The head is not mounted on the first pass; the actions appear with it on the next.
  if (slot === null) return null;
  const items = actionsOf(children).map(({ key, action }) => ({
    key,
    row: action,
    // Drawn outside the head, so the head's fieldset does not reach it: its own does.
    menu: (
      <fieldset className="panel-action-set" disabled={locked}>
        <MenuAction>{action}</MenuAction>
      </fieldset>
    ),
  }));
  // Nothing to show (each action is conditional): no row, so the head draws no line for it.
  if (items.length === 0) return null;
  return createPortal(
    <PanelHeadStyle>
      <OverflowRow
        items={items}
        measure="row"
        moreSize={HEAD_ACTION_PX}
        className="panel-head-actions"
        testId="panel-actions"
        moreTestId="panel-actions-more"
        menuTestId="panel-actions-menu"
      />
    </PanelHeadStyle>,
    slot,
  );
}

export function SplitPane({
  list,
  title,
  children,
  onClose,
  onDeleted,
  closeOnEscape = true,
  storageKey,
  labels,
  testId,
  leave,
  onDiscard,
  outOfList = null,
}: {
  list: ReactNode;
  /** The panel's heading. */
  title: ReactNode;
  /** The panel's content; `null` closes the panel and gives the list the row. */
  children: ReactNode | null;
  /** False while leaving would drop what is being typed: Escape then does nothing. */
  closeOnEscape?: boolean;
  storageKey: string;
  testId: string;
  /** The page's own `usePanelLeave()`, where the page guards openers of its own with it. */
  leave?: PanelLeave;
  /** Drops the open form's edit: called when the reader chooses Discard, before they leave. */
  onDiscard?: () => void;
  /**
   * REQ-2277 rule 9: the item the address names that the list leaves out (useRememberedDetail's
   * `outOfList`), said once above the list.
   */
  outOfList?: OutOfList | null;
} & Dismissal) {
  const { t } = useTranslation();
  const ownLeave = usePanelLeave();
  const leaving = leave ?? ownLeave;
  // The panel's own ways out -- its close, its back, Escape -- ask first when its form has changes.
  const edge = onDeleted !== undefined;
  const close = () => {
    if (onClose) leaving.guard(onClose);
  };
  const open = children !== null;
  // REQ-2277 rule 11: pinned until this viewer collapses it, and as it was left on coming back.
  const [pinned, setPinned] = useState(
    () => readCollapsibleStates()[DETAIL_PANELS]?.[storageKey] ?? true,
  );
  const [peeking, setPeeking] = useState(false);
  const collapsed = edge && open && !pinned;
  const kept = useRef(pinned);
  useEffect(() => {
    if (kept.current === pinned) return;
    kept.current = pinned;
    writeCollapsibleState(DETAIL_PANELS, { [storageKey]: pinned });
  }, [pinned, storageKey]);
  const collapse = () => {
    setPinned(false);
    setPeeking(false);
  };
  const pin = () => {
    setPinned(true);
    setPeeking(false);
  };
  // A different item shown while collapsed was chosen to be seen: the panel is pinned for it. The
  // first one shown is the page's opening (a link, a reload), which keeps the panel as it was left.
  const titleKey = typeof title === "string" || typeof title === "number" ? String(title) : "";
  const [shownTitle, setShownTitle] = useState(open ? titleKey : "");
  if (edge && open && titleKey !== "" && titleKey !== shownTitle) {
    setShownTitle(titleKey);
    if (shownTitle !== "" && !pinned) pin();
  }
  // A row chosen in the list (ListRow, through the leave guard) pins the panel too: it is what the
  // reader asked to see, even when it is the item already selected.
  const guarded = useMemo<PanelLeave>(
    () =>
      edge
        ? {
            ...leaving,
            guard: (go) =>
              leaving.guard(() => {
                go();
                setPinned(true);
                setPeeking(false);
              }),
          }
        : leaving,
    [edge, leaving],
  );
  const rowRef = useRef<HTMLDivElement>(null);
  const [rowWidth, setRowWidth] = useState<number | null>(null);
  const [expanded, setExpanded] = useState(false);
  const [actionsSlot, setActionsSlot] = useState<HTMLFieldSetElement | null>(null);
  const [noticeSlot, setNoticeSlot] = useState<HTMLDivElement | null>(null);
  // REQ-2198: a delete in progress (PanelDelete) locks the panel -- its fields and actions are
  // disabled until it settles -- and marks its item's row in the list as being deleted.
  const {
    locked,
    deleting,
    api: deletingApi,
  } = usePanelDeleting(open, (onClose ?? onDeleted) as () => void);

  const {
    ref,
    size: width,
    startResize,
    onHandleKeyDown,
  } = useResizableSize<HTMLElement>(storageKey, {
    // Not moved yet: the panel takes its share of the row (see `shown`).
    initial: 0,
    min: PANEL_MIN,
    max: () => (rowRef.current ? rowRef.current.clientWidth : window.innerWidth) - LIST_MIN,
  });

  // The row's own width decides whether the two fit side by side: Polly open beside the page
  // narrows the row without narrowing the window.
  useLayoutEffect(() => {
    const row = rowRef.current;
    if (!row) return;
    setRowWidth(row.clientWidth);
    const observer = new ResizeObserver(() => setRowWidth(row.clientWidth));
    observer.observe(row);
    return () => observer.disconnect();
  }, []);
  // A row that reports no width has not been laid out (a test's document): side by side.
  const narrow = rowWidth !== null && rowWidth > 0 && rowWidth < SIDE_BY_SIDE_MIN;
  // About 60% of the row until the handle is moved: Polly open beside the page leaves the list
  // its share too. A row that reports no width has not been laid out: the window's stands in.
  const row = rowWidth !== null && rowWidth > 0 ? rowWidth : window.innerWidth;
  const shown = Math.max(
    PANEL_MIN,
    width > 0 ? Math.min(width, row - LIST_MIN) : Math.round(row * 0.6),
  );
  const alone = open && !collapsed && (narrow || expanded);

  // Focus goes into the panel when it opens and back to where it was when it closes.
  const returnFocus = useRef<Element | null>(null);
  const edgeRef = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (open) {
      returnFocus.current = document.activeElement;
      // A modal dialog over the page keeps the focus: a panel opening under it (a linked item whose
      // data arrives after a first visit's welcome is up) would otherwise take the reader's Escape
      // for the dialog as its own close.
      // Opened collapsed, as it was left (a hidden panel): the reader stays where they are.
      if (!document.activeElement?.closest('[aria-modal="true"]') && !ref.current?.hidden) {
        ref.current?.focus();
      }
      return;
    }
    const back = returnFocus.current;
    returnFocus.current = null;
    if (back instanceof HTMLElement && back.isConnected) back.focus();
  }, [open, ref]);
  // Collapsed, the focus goes to the bar, from which a key pins it again; pinned, into the panel.
  const wasCollapsed = useRef(collapsed);
  useEffect(() => {
    if (wasCollapsed.current === collapsed) return;
    wasCollapsed.current = collapsed;
    if (!open) return;
    if (collapsed) edgeRef.current?.focus();
    else ref.current?.focus();
  }, [collapsed, open, ref]);

  const onPanelKeyDown = (e: KeyboardEvent) => {
    // A menu or a picker inside the panel that used Escape to close itself has claimed it. So has
    // one drawn in a portal (a popover's dropdown, a menu): React passes its keys up to the panel,
    // but it is not in the panel, and its Escape is its own.
    if (e.key !== "Escape" || e.defaultPrevented || !closeOnEscape) return;
    if (!e.currentTarget.contains(e.target as Node)) return;
    e.stopPropagation();
    // REQ-2277 rule 11: collapsing drops nothing, so it asks nothing.
    if (edge) {
      collapse();
      return;
    }
    // The same way out as the panel's close: a form with unsaved changes asks first.
    close();
  };
  const provided = (node: ReactNode) => (
    <PanelLeaveContext.Provider value={guarded}>
      <DeletingKeysContext.Provider value={deleting}>{node}</DeletingKeysContext.Provider>
    </PanelLeaveContext.Provider>
  );

  const panel = (
    <aside
      ref={ref}
      tabIndex={-1}
      className="split-pane__panel"
      aria-label={labels.panel}
      data-alone={alone || undefined}
      // REQ-2277 rule 11: collapsed, it is drawn only while peeked, over the list.
      hidden={collapsed && !peeking}
      data-peek={(collapsed && peeking) || undefined}
      style={
        alone ? undefined : { width: collapsed ? Math.min(shown, row - PEEK_LIST_MIN) : shown }
      }
      onKeyDown={onPanelKeyDown}
      data-testid={`${testId}-panel`}
    >
      <div className="split-pane__head">
        <PanelHeadStyle>
          {narrow && (
            <Button
              leftSection={<ArrowLeft size={14} />}
              onClick={edge ? collapse : close}
              data-testid={`${testId}-back`}
            >
              {labels.backToList}
            </Button>
          )}
          {/* The name, then a thin line, then the actions, on one line that never wraps: the
            actions that do not fit move into their (...) menu (PanelActions). The line is the
            name's own trailing edge (App.css), adds nothing to the reading order, and is not
            drawn when the head has no actions. */}
          <Title order={4} className="split-pane__title" data-testid={`${testId}-title`}>
            {title}
          </Title>
          {/* A fieldset, so a delete in progress disables every action put here. */}
          <fieldset
            className="split-pane__actions"
            ref={setActionsSlot}
            disabled={locked}
            data-testid={`${testId}-actions`}
          />
          {!narrow && !collapsed && (
            <ActionIcon
              aria-label={expanded ? labels.restore : labels.expand}
              aria-pressed={expanded}
              onClick={() => setExpanded((v) => !v)}
              data-testid={`${testId}-expand`}
            >
              {expanded ? <Minimize2 size={16} /> : <Maximize2 size={16} />}
            </ActionIcon>
          )}
          {edge ? (
            // Collapsed (peeked), the same button and the same keys pin it back.
            <ShortcutActionIcon
              shortcut="panel"
              label={t(collapsed ? "collapsible.showPanel" : "collapsible.hidePanel")}
              onClick={collapsed ? pin : collapse}
              data-testid={`${testId}-collapse`}
            >
              {collapsed ? <PanelRightOpen size={16} /> : <PanelRightClose size={16} />}
            </ShortcutActionIcon>
          ) : (
            <ActionIcon
              aria-label={(labels as SplitPaneLabels).close}
              onClick={close}
              data-testid={`${testId}-close`}
            >
              <X size={16} />
            </ActionIcon>
          )}
        </PanelHeadStyle>
      </div>
      {/* What a form in the panel has to say of itself (a refused save): pinned too. */}
      <div className="split-pane__notice" ref={setNoticeSlot} />
      {/* A fieldset, so a delete in progress disables the panel's fields; inert, so it
          disables what is clickable without being a field too. */}
      <fieldset
        className="split-pane__body"
        disabled={locked}
        inert={locked}
        aria-busy={locked || undefined}
        data-testid={`${testId}-body`}
      >
        <PanelActionsContext.Provider value={actionsSlot}>
          <PanelLockedContext.Provider value={locked}>
            <PanelNoticeContext.Provider value={noticeSlot}>
              <PanelDeletingContext.Provider value={deletingApi}>
                <PanelExpandedContext.Provider value={expanded && !narrow}>
                  {provided(children)}
                </PanelExpandedContext.Provider>
              </PanelDeletingContext.Provider>
            </PanelNoticeContext.Provider>
          </PanelLockedContext.Provider>
        </PanelActionsContext.Provider>
      </fieldset>
    </aside>
  );

  return (
    <div className="split-pane" ref={rowRef} data-testid={testId}>
      <div className="split-pane__list" hidden={alone}>
        <DetailOutOfList outOfList={outOfList} />
        {provided(list)}
      </div>
      {/* In the page only while it is asking: a pane that asks nothing holds no dialog. It
          goes with the answer, at once -- there is no closing dialog left behind it. */}
      {leaving.asking !== null && (
        <ConfirmDialog
          opened
          title={t("common.discardTitle")}
          consequence={t("common.discardBody", { what: leaving.asking })}
          confirmLabel={t("common.discard")}
          onCancel={() => leaving.answer(false)}
          onConfirm={() => {
            onDiscard?.();
            leaving.answer(true);
          }}
          testId="discard-changes"
        />
      )}
      {open && (
        <>
          {!alone && !collapsed && (
            <SplitHandle
              orientation="vertical"
              label={labels.resize}
              onPointerDown={startResize}
              onKeyDown={onHandleKeyDown}
              testId={`${testId}-handle`}
            />
          )}
          {edge ? (
            <div
              className="split-pane__dock"
              data-collapsed={collapsed || undefined}
              data-alone={alone || undefined}
              onMouseLeave={() => setPeeking(false)}
              data-testid={`${testId}-dock`}
            >
              {collapsed && (
                <EdgeBar
                  ref={edgeRef}
                  title={title}
                  label={t("collapsible.showPanel")}
                  onPeek={() => setPeeking(true)}
                  onPin={pin}
                  testId={`${testId}-edge`}
                />
              )}
              {panel}
            </div>
          ) : (
            panel
          )}
        </>
      )}
    </div>
  );
}
