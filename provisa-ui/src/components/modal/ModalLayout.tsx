// Copyright (c) 2026 Kenneth Stott
// Canary: 0d7c9a35-81e4-4f2b-b6a3-e94f50c2d718
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 10: the one modal dialog layout. Every dialog is a ModalLayout: its title at the
// top, its content in a body that scrolls, and its buttons in a fixed bar at its bottom, outside
// the scrolling content, so scrolling the content never hides them (as the relationship discovery
// dialog first did). modalGuard.test.ts fails a file that renders Mantine's Modal itself, or a
// dialog button outside the bar.

import { useEffect, useRef, useState, type ReactNode } from "react";
import { Modal, type ModalProps } from "@mantine/core";
import { FormReadContext } from "../form/formRead";
import { PanelActionsContext, PanelNoticeContext } from "../list/panelActions";
import { ModalEscapeContext, ModalFooterContext } from "./modalFooter";
import { CONFIRMATION_ATTR } from "./confirmation";
import { isFormContent } from "./formDialog";
import { dialogOpened } from "./openedDialogs";
import { inPolly, POLLY_ATTR, POLLY_DIALOG_Z, POLLY_PANEL_SHARD } from "./pollyLayer";

export interface ModalLayoutProps extends ModalProps {
  /** The dialog's content. A `FormFooter` anywhere inside it (in this file or a component it
   *  renders) is drawn in the dialog's fixed button bar, not where it stands in the content: the
   *  dialog's actions go in a `FormFooter` (`onSave`/`submit`, `onCancel`, `action`, and further
   *  buttons as its children). A `FormFooter submit` names its `<form>` with `form`, since the bar
   *  is outside the form's element. */
  children?: ReactNode;
  /**
   * The content fills the dialog's height and scrolls parts of itself (a table under a pinned
   * header, an editor): the body is a flex column that does not scroll as a whole, and a child
   * that takes `flex: 1` with `minHeight: 0` gets the height left. Left out, the body scrolls as
   * a whole, which is what every other dialog wants.
   */
  fill?: boolean;
  /** The content meets the dialog's edges: the body has no inset of its own (a canvas, a graph,
   *  a workbench that draws its own). The title and the bar keep theirs. */
  flush?: boolean;
  /** A dialog Polly opens (her approval prompt): drawn above her panel, and part of her, so the
   *  dialog beneath ignores clicks and keys in it (REQ-2277, amended 2026-12-16). */
  polly?: boolean;
  /** A confirmation: it asks the person something, and only the person answers it. Polly's steps
   *  act on nothing while it is open (confirmation.ts, REQ-2457). dialogGuard.test.ts requires it
   *  of every dialog the inventory calls a confirmation. */
  confirmation?: boolean;
}

function join(...names: (string | undefined | false)[]): string {
  return names.filter(Boolean).join(" ");
}

/**
 * A modal dialog: Mantine's Modal (focus trap, `role="dialog"`, focus restored on close), with a
 * scrolling body and a fixed button bar. It takes every prop Mantine's Modal takes; `padding` sets
 * the inset of both the body and the bar. The bar is not drawn while no button is in it.
 *
 * REQ-2277 (amended 2026-12-16), done here once for every dialog:
 * - A form dialog (its content holds a field, `isFormContent`) never closes on a click outside it:
 *   only Cancel, its close button or Escape close it. A confirmation or a picker still closes on
 *   an outside click unless it says `closeOnClickOutside={false}`.
 * - Polly sits above the dialog (pollyLayer.ts): a click in her lands on her, not on the overlay;
 *   Escape pressed in her is hers; the dialog's scroll lock lets her scroll; the focus trap moves
 *   focus only on Tab from the dialog's own edge, so she keeps focus and typing.
 */
export function ModalLayout({
  children,
  fill = false,
  flush = false,
  classNames,
  // Mantine Modal's own default for the prop, stated here so the footer knows whether Cancel's
  // Esc hint is true (REQ-2369); it is passed on unchanged.
  closeOnEscape = true,
  // Mantine Modal's own default, read here when the overlay is clicked.
  closeOnClickOutside = true,
  polly = false,
  confirmation = false,
  overlayProps,
  removeScrollProps,
  ...rest
}: ModalLayoutProps) {
  const [bar, setBar] = useState<HTMLDivElement | null>(null);
  const scroll = useRef<HTMLDivElement | null>(null);
  const root = useRef<HTMLDivElement | null>(null);
  const own = typeof classNames === "object" && classNames !== null ? classNames : {};
  const { opened, onClose } = rest;

  // What is drawn over a page's own content, not a dialog itself, closes as a dialog opens.
  useEffect(() => {
    if (opened) dialogOpened();
  }, [opened]);

  // Escape is handled here, not by Mantine, so a key pressed in Polly (her panel or a dialog she
  // opened) does not close a dialog beneath her. Mantine's check is kept: not while composing, and
  // not from an element that stops it (`data-mantine-stop-propagation`).
  useEffect(() => {
    if (!opened || !closeOnEscape) return undefined;
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.isComposing) return;
      const target = event.target;
      if (target instanceof Element) {
        if (target.getAttribute("data-mantine-stop-propagation") === "true") return;
        if (inPolly(target) && !(root.current?.contains(target) ?? false)) return;
      }
      onClose();
    };
    window.addEventListener("keydown", onKey, { capture: true });
    return () => window.removeEventListener("keydown", onKey, { capture: true });
  }, [opened, closeOnEscape, onClose]);

  return (
    <Modal
      {...rest}
      ref={root}
      {...(polly ? { [POLLY_ATTR]: "dialog", zIndex: rest.zIndex ?? POLLY_DIALOG_Z } : {})}
      {...(confirmation ? { [CONFIRMATION_ATTR]: opened ? "dialog" : "closed" } : {})}
      closeOnEscape={false}
      closeOnClickOutside={false}
      overlayProps={{
        ...overlayProps,
        onClick: (event) => {
          overlayProps?.onClick?.(event);
          if (closeOnClickOutside && !isFormContent(scroll.current)) onClose();
        },
      }}
      removeScrollProps={{
        ...removeScrollProps,
        shards: [...(removeScrollProps?.shards ?? []), POLLY_PANEL_SHARD],
      }}
      classNames={{
        ...own,
        content: join("modal-layout__content", own.content),
        body: join("modal-layout__body", own.body),
      }}
    >
      {/* A dialog opened from a detail panel is not part of that panel: its forms' buttons go in
          the dialog's bar, never in the panel's head behind it. Nor is it part of a form drawn read
          (FormRead) it is opened from: its own form is filled in and saved. */}
      <PanelActionsContext.Provider value={undefined}>
        <PanelNoticeContext.Provider value={undefined}>
          <ModalFooterContext.Provider value={bar}>
            <ModalEscapeContext.Provider value={closeOnEscape}>
              <FormReadContext.Provider value={false}>
                <div
                  ref={scroll}
                  className={join(
                    "modal-layout__scroll",
                    fill && "modal-layout__scroll--fill",
                    flush && "modal-layout__scroll--flush",
                  )}
                  data-modal-scroll
                >
                  {children}
                </div>
              </FormReadContext.Provider>
            </ModalEscapeContext.Provider>
          </ModalFooterContext.Provider>
        </PanelNoticeContext.Provider>
      </PanelActionsContext.Provider>
      <div ref={setBar} className="modal-layout__bar" data-testid="modal-footer-bar" />
    </Modal>
  );
}
