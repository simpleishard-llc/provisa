// Copyright (c) 2026 Kenneth Stott
// Canary: 76fe0367-6384-4206-ba68-09a70380a34a
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { closeCompletion, completionStatus } from "@codemirror/autocomplete";
import { EditorView } from "@codemirror/view";

/**
 * Drops a completion still loading when the editor loses focus. @codemirror/autocomplete closes
 * an open popup on blur, but a query that answers after the blur opens its popup anyway, and it
 * then stands over whatever took the focus. The close is deferred like the library's own, so it
 * never dispatches inside an update.
 */
export const closePendingCompletionOnBlur = EditorView.domEventHandlers({
  blur(_event, view) {
    if (completionStatus(view.state) !== "pending") return false;
    setTimeout(() => {
      if (!view.hasFocus) closeCompletion(view);
    }, 0);
    return false;
  },
});
