// Copyright (c) 2026 Kenneth Stott
// Canary: 5a3d8e16-9c42-4f7b-b1e0-2d6f4a8c9e57
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useCallback } from "react";
import { useGraphiQL } from "@graphiql/react";
import { useEditorInsert } from "../lib/editorInsert";

/** REQ-2433: a query from Polly's answer is put in at the operation editor's cursor, and not run.
 *  GraphiQL sets its editor asynchronously; until it has, the page publishes no insert. */
export function InsertFromPolly() {
  const queryEditor = useGraphiQL((s) => s.queryEditor);
  return queryEditor ? <PublishInsert editor={queryEditor} /> : null;
}

/** GraphiQL's operation editor, as its store holds it. */
type QueryEditor = NonNullable<Parameters<Parameters<typeof useGraphiQL>[0]>[0]["queryEditor"]>;

function PublishInsert({ editor }: { editor: QueryEditor }) {
  const insert = useCallback(
    (text: string) => {
      // The editor always holds a model, so it has a selection.
      const selection = editor.getSelection()!;
      editor.executeEdits("polly", [{ range: selection, text, forceMoveMarkers: true }]);
      editor.focus();
    },
    [editor],
  );
  useEditorInsert("/query", insert);
  return null;
}
