// Copyright (c) 2026 Kenneth Stott
// Canary: b3d4f092-142a-4cdf-b3aa-283f259cbf67
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 17: the one table of the UI's keyboard shortcuts. Each shortcut has one binding,
// written once for Mantine's hotkey matcher and once for a CodeMirror keymap, and one label in the
// viewer's OS key names (Cmd on macOS, Ctrl elsewhere), so a button that binds a shortcut shows
// the keys that press it. The run keys are the dialogs' submit keys (REQ-2369, modalKeys.ts).

import { useEffect } from "react";
import { getHotkeyHandler, useCallbackRef } from "@mantine/hooks";
import { IS_MAC, submitKeyLabel } from "../modal/modalKeys";

interface Shortcut {
  /** For Mantine's hotkey matcher: "mod" is Cmd on macOS, Ctrl elsewhere. */
  hotkey: string;
  /** For a CodeMirror keymap: "Mod" is Cmd on macOS, Ctrl elsewhere. */
  keymapKey: string;
  label: (mac: boolean) => string;
  /** For aria-keyshortcuts. */
  ariaKeys: (mac: boolean) => string;
}

const SHORTCUTS = {
  /** A work surface's primary action: run the query, send the request. */
  run: {
    hotkey: "mod+Enter",
    keymapKey: "Mod-Enter",
    label: submitKeyLabel,
    ariaKeys: (mac: boolean) => (mac ? "Meta+Enter" : "Control+Enter"),
  },
  /** REQ-2277 rule 11: collapse a list's detail panel to its edge bar, and pin it back. */
  panel: {
    hotkey: "mod+\\",
    keymapKey: "Mod-\\",
    label: (mac: boolean) => (mac ? "\u2318\\" : "Ctrl+\\"),
    ariaKeys: (mac: boolean) => (mac ? "Meta+\\" : "Control+\\"),
  },
  /** REQ-2436: ask Polly about what has focus, in a box anchored there. Not Mod-I: CodeMirror's
   *  default keymap selects the enclosing syntax node with it. */
  askPolly: {
    hotkey: "mod+'",
    keymapKey: "Mod-'",
    label: (mac: boolean) => (mac ? "\u2318'" : "Ctrl+'"),
    ariaKeys: (mac: boolean) => (mac ? "Meta+'" : "Control+'"),
  },
} satisfies Record<string, Shortcut>;

export type ShortcutId = keyof typeof SHORTCUTS;

/** The keys that press a shortcut, as this OS names them. */
export function shortcutLabel(id: ShortcutId, mac: boolean = IS_MAC): string {
  return SHORTCUTS[id].label(mac);
}

/** The shortcut's keys for an element's aria-keyshortcuts. */
export function shortcutAriaKeys(id: ShortcutId, mac: boolean = IS_MAC): string {
  return SHORTCUTS[id].ariaKeys(mac);
}

/** The shortcut's key for a CodeMirror keymap entry, for an editor that runs on it. */
export function shortcutKeymapKey(id: ShortcutId): string {
  return SHORTCUTS[id].keymapKey;
}

/**
 * While `enabled`, the shortcut calls `run` from anywhere on the page, an editor or a text box
 * included. It listens before the page's own handlers (capture), so an editor's default binding
 * for the same keys (CodeMirror's Mod-Enter inserts a line) does not take it first. Inside an open
 * dialog the keys are the dialog's own (REQ-2369), so the page's shortcut leaves them alone.
 * Called only by ShortcutButton, which shows the keys it binds.
 */
export function useShortcut(id: ShortcutId, run: () => void, enabled: boolean) {
  const latest = useCallbackRef(run);
  useEffect(() => {
    if (!enabled) return;
    const handle = getHotkeyHandler([
      [
        SHORTCUTS[id].hotkey,
        (e: KeyboardEvent) => {
          e.preventDefault();
          e.stopPropagation();
          latest();
        },
        { preventDefault: false },
      ],
    ]);
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.repeat || e.defaultPrevented) return;
      if (e.target instanceof Element && e.target.closest('[role="dialog"]')) return;
      handle(e);
    };
    window.addEventListener("keydown", onKeyDown, true);
    return () => window.removeEventListener("keydown", onKeyDown, true);
  }, [id, enabled, latest]);
}

/**
 * REQ-2436: while `enabled`, the shortcut presses the trigger (`[triggerAttr]`) of the region
 * (`[hostAttr]`) that holds focus: one binding for every place that offers it, each region saying
 * which of its buttons the keys press. The trigger shows the keys in its tooltip.
 */
export function useShortcutForFocus(
  id: ShortcutId,
  hostAttr: string,
  triggerAttr: string,
  enabled: boolean,
) {
  useShortcut(
    id,
    () => {
      const focused = document.activeElement;
      const host = focused instanceof Element ? focused.closest(`[${hostAttr}]`) : null;
      const trigger = host?.querySelector<HTMLElement>(`[${triggerAttr}]`);
      trigger?.click();
    },
    enabled,
  );
}
