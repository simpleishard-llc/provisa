// Copyright (c) 2026 Kenneth Stott
// Canary: 7c3e91a8-5d2f-4b06-9e14-a8f7d3b20c65
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2369: the keyboard shortcuts of a dialog's buttons. The primary button's is Cmd+Enter on
// macOS and Ctrl+Enter elsewhere, from anywhere in the dialog (a text area included); the cancel
// button's is Esc. In a dialog whose primary action is destructive the submit shortcut goes to
// the cancel button, so a reflex keystroke never destroys anything.

import { useEffect } from "react";

export function isMacPlatform(userAgent: string): boolean {
  return /Mac|iPhone|iPad/i.test(userAgent);
}

export function submitKeyLabel(mac: boolean): string {
  return mac ? "\u2318\u21B5" : "Ctrl+\u21B5";
}

/** Detected once, when the module loads. */
export const IS_MAC: boolean = isMacPlatform(navigator.userAgent);

export const SUBMIT_KEY_LABEL: string = submitKeyLabel(IS_MAC);
export const CANCEL_KEY_LABEL = "Esc";

/** Marks the dialog's primary button, for the submit shortcut to press. */
export const PRIMARY_ATTR = "data-modal-primary";
/** Marks the dialog's cancel button. */
export const CANCEL_ATTR = "data-modal-cancel";

/**
 * While the footer is mounted, the dialog around `bar` presses its primary button on the submit
 * shortcut (its cancel button when `destructive`, or when the bar holds a destructive confirm).
 * Esc is the dialog's own close (Mantine's), which the cancel button's hint names.
 */
export function useModalSubmitShortcut(bar: HTMLElement | null | undefined, destructive: boolean) {
  useEffect(() => {
    if (!bar) return;
    const dialog = bar.closest<HTMLElement>('[role="dialog"]');
    if (!dialog) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== "Enter" || e.repeat || e.defaultPrevented) return;
      if (!(IS_MAC ? e.metaKey : e.ctrlKey)) return;
      const toCancel = destructive || bar.querySelector('[data-tone="destructive"]') !== null;
      const marked = bar.querySelector<HTMLElement>(
        toCancel ? `[${CANCEL_ATTR}]` : `[${PRIMARY_ATTR}]`,
      );
      // A primary the footer wrapped (an action that is not a Button itself) holds its button.
      const target = marked?.matches("button") ? marked : marked?.querySelector("button");
      if (!target) return;
      e.preventDefault();
      target.click();
    };
    dialog.addEventListener("keydown", onKeyDown);
    return () => dialog.removeEventListener("keydown", onKeyDown);
  }, [bar, destructive]);
}
