// Copyright (c) 2026 Kenneth Stott
// Canary: 6867a683-7199-43a6-a9bc-5451cc438399
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A dialog opening, told to what is drawn over a page's own content (a graph node's ring): it
// closes, so none of it stands behind the dialog or is left when the dialog closes.

const listeners = new Set<() => void>();

/** A dialog (ModalLayout) has opened. */
export function dialogOpened(): void {
  for (const listener of [...listeners]) listener();
}

/** Calls `listener` each time a dialog opens; the function returned stops it. */
export function onDialogOpened(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}
