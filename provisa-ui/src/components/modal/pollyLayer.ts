// Copyright (c) 2026 Kenneth Stott
// Canary: 1e396682-4467-41dd-85f5-5c22003fe48e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 (amended 2026-12-16, DIALOGS AND POLLY): Polly's panel and her approval prompts sit
// above any open dialog. Everything of Polly's carries POLLY_ATTR; ModalLayout reads it so a click,
// a key or a scroll inside her never counts against the dialog beneath.

import { useLayoutEffect, useSyncExternalStore } from "react";
import { getDefaultZIndex } from "@mantine/core";

/** The attribute on every element of Polly's (her panel, her toggle, the dialogs she opens). */
export const POLLY_ATTR = "data-polly";

/** Every dialog's layer (Mantine's Modal default). */
const DIALOG_Z = Number(getDefaultZIndex("modal"));

/** Polly's panel and toggle: above every dialog's overlay and content. Popovers and tooltips
 *  (Mantine's "popover" layer) stay above her. */
export const POLLY_Z = DIALOG_Z + 1;

/** A dialog Polly opens (her approval prompt): above her panel, so it is never behind it. */
export const POLLY_DIALOG_Z = DIALOG_Z + 2;

/** Whether `target` is part of Polly: her panel, her toggle, or a dialog she opened. */
export function inPolly(target: EventTarget | null): boolean {
  return target instanceof Element && target.closest(`[${POLLY_ATTR}]`) !== null;
}

/** The room Polly's open panel takes at the window's end, as a CSS length on the document (App.css
 *  declares it 0px: she is closed). */
const POLLY_ROOM = "--polly-room";

/**
 * REQ-2277 (amended 2026-12-21, DIALOGS BESIDE POLLY): says how wide Polly's panel is while it is
 * open, null while it is closed. Every dialog lays out in the window less this (App.css), so it
 * moves as she opens, closes or is resized.
 */
export function usePollyRoom(width: number | null): void {
  useLayoutEffect(() => {
    if (width === null) return undefined;
    const root = document.documentElement;
    root.style.setProperty(POLLY_ROOM, `${width}px`);
    return () => {
      root.style.removeProperty(POLLY_ROOM);
    };
  }, [width]);
}

/** What always remains of the window beside Polly's open panel: the page's and its dialogs' (px). */
const LEFT_BESIDE_POLLY = 480;

/** The least and the most Polly's panel is wide (px). */
export const POLLY_MIN_WIDTH = 320;
const POLLY_MAX_WIDTH = 900;

/**
 * REQ-2277: the widest Polly's panel is in the window as it is now, so a dialog beside her keeps the
 * room to narrow and wrap. A window too narrow for both keeps her at her least.
 */
export function pollyWidthCap(): number {
  return Math.max(
    POLLY_MIN_WIDTH,
    Math.min(POLLY_MAX_WIDTH, window.innerWidth - LEFT_BESIDE_POLLY),
  );
}

function onWindowResize(changed: () => void): () => void {
  window.addEventListener("resize", changed);
  return () => window.removeEventListener("resize", changed);
}

/** The width Polly's panel is drawn at: the kept one, or the cap while the window has no room for it.
 *  The kept width is untouched, so she grows back with the window. */
export function useDrawnPollyWidth(kept: number): number {
  return Math.min(kept, useSyncExternalStore(onWindowResize, pollyWidthCap));
}

/** Polly's panel, looked up when read, so a dialog's scroll lock lets her scroll (a
 *  react-remove-scroll shard is read on every wheel and touch event). */
export const POLLY_PANEL_SHARD = {
  get current(): HTMLElement | null {
    return document.querySelector<HTMLElement>(`[${POLLY_ATTR}="panel"]`);
  },
};
