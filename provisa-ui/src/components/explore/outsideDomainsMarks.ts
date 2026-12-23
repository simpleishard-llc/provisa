// Copyright (c) 2026 Kenneth Stott
// Canary: d44da6de-4a78-4845-b5a8-17c4c0862f45
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { Extension } from "@codemirror/state";
import { Decoration, EditorView } from "@codemirror/view";
import type { NamedObject } from "../../lib/queryNames/names";

/** REQ-2376 (amended 2026-12-23): each of ``names`` underlined as information, never as an error,
 * with ``why`` on hover. The names are those of the text the editor holds; one past its end (the
 * text just changed) is left until they are read again. */
export function outsideDomainsMarks(
  names: readonly NamedObject[],
  why: (n: NamedObject) => string,
): Extension {
  return EditorView.decorations.of((view) =>
    Decoration.set(
      names
        .filter((n) => n.to <= view.state.doc.length && n.from < n.to)
        .map((n) =>
          Decoration.mark({
            class: "outside-domains-mark",
            attributes: { title: why(n) },
          }).range(n.from, n.to),
        ),
      true,
    ),
  );
}
