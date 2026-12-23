// Copyright (c) 2026 Kenneth Stott
// Canary: 0629b389-d972-49e9-bf16-87dc5a88f726
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useEffect } from "react";
import { useTranslation } from "react-i18next";
import * as monaco from "monaco-editor";
import { useGraphiQL } from "@graphiql/react";
import type { NamedObject } from "../lib/queryNames/names";

/** The marks the GraphQL language service puts on the editor (its language's id). */
const SERVICE = "graphql";
const OUTSIDE = "provisa-outside-domains";
/** What the service says of a name its schema, the selected domains', does not have. */
const NOT_IN_SCHEMA = /^(?:Cannot query field|Unknown type)\b/;

/** REQ-2376 (amended 2026-12-23): in the query editor, each of ``names`` (outside the selected
 * domains, and the role's to read) is marked as that, naming its domain, where the language service
 * marked it as an error. ``onText`` is told the open tab's text. */
export function OutsideDomainNames({
  names,
  onText,
}: {
  names: readonly NamedObject[];
  onText: (text: string) => void;
}) {
  const { t } = useTranslation();
  const text = useGraphiQL((s) => s.tabs[s.activeTabIndex].query ?? "");
  const queryEditor = useGraphiQL((s) => s.queryEditor);
  useEffect(() => onText(text), [text, onText]);

  useEffect(() => {
    const model = names.length > 0 ? queryEditor?.getModel() : null;
    if (!model) return;
    const ranges = names.map((n) => {
      const from = model.getPositionAt(n.from);
      const to = model.getPositionAt(n.to);
      return { n, range: monaco.Range.fromPositions(from, to) };
    });
    monaco.editor.setModelMarkers(
      model,
      OUTSIDE,
      ranges.map(({ n, range }) => ({
        ...range,
        severity: monaco.MarkerSeverity.Info,
        message: t("queryDomains.outside", { names: n.text, domain: n.domains.join(", ") }),
      })),
    );
    const isOutside = (m: monaco.editor.IMarker) =>
      NOT_IN_SCHEMA.test(m.message) &&
      ranges.some(({ range }) =>
        range.containsPosition({ lineNumber: m.startLineNumber, column: m.startColumn }),
      );
    // The service marks again after each change and each schema; what it marks outside is taken off
    // as it does. Taking none off changes nothing, so this ends with its own change.
    const sweep = () => {
      const held = monaco.editor.getModelMarkers({ resource: model.uri, owner: SERVICE });
      const kept = held.filter((m) => !isOutside(m));
      if (kept.length < held.length) monaco.editor.setModelMarkers(model, SERVICE, kept);
    };
    sweep();
    const listening = monaco.editor.onDidChangeMarkers((changed) => {
      if (changed.some((uri) => uri.toString() === model.uri.toString())) sweep();
    });
    return () => {
      listening.dispose();
      if (!model.isDisposed()) monaco.editor.setModelMarkers(model, OUTSIDE, []);
    };
  }, [names, queryEditor, t]);
  return null;
}
