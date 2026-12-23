// Copyright (c) 2026 Kenneth Stott
// Canary: 81e12224-353f-44cc-8bf1-39868b0b7f50
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useCallback, useEffect, useMemo, useState } from "react";
import type { GraphQLSchema } from "graphql";
import { useModelNames } from "../api/modelNames";
import { useBringDomains, useOutsideNames, useSelectionNarrows } from "../hooks/useQueryDomains";
import { hasNoStatement } from "../lib/noStatement";
import { graphqlNames } from "../lib/queryNames/graphql";
import type { NamedObject } from "../lib/queryNames/names";
import { introspect, introspectedSchemas, introspectionKey } from "./graphiqlSchemas";

const NO_NAMES: readonly NamedObject[] = [];

/** The GraphQL page's part of REQ-2376 (amended 2026-12-23): what the editor's text names outside
 * the selected domains, and why it could not be told; ``handed``'s domains are brought in. */
export function useGraphqlQueryDomains(
  roleHeader: string | null,
  serverSchemaVersion: number | null,
  handed: { query: string; seq: number } | null,
  editorText: string,
): { outside: readonly NamedObject[]; lookupError: string | null } {
  // REQ-2376 (amended 2026-12-23): while the selection leaves domains out, the names in the editor
  // are looked up in the role's whole schema, so one outside it is told from one that does not
  // exist; and a query handed over brings its domains into the selection.
  const narrows = useSelectionNarrows();
  const looksUp = narrows && (handed !== null || !hasNoStatement(editorText, "graphql"));
  const { names: model, error: modelError } = useModelNames(roleHeader, looksUp);
  const [whole, setWhole] = useState<{ key: string; schema: GraphQLSchema } | null>(null);
  const [wholeError, setWholeError] = useState<string | null>(null);
  const wholeKey =
    roleHeader === null || serverSchemaVersion === null
      ? null
      : introspectionKey(roleHeader, "", serverSchemaVersion);
  useEffect(() => {
    if (!looksUp || roleHeader === null || serverSchemaVersion === null || wholeKey === null)
      return;
    const controller = new AbortController();
    const cached = introspectedSchemas.get(wholeKey);
    (cached
      ? Promise.resolve(cached)
      : introspect(roleHeader, "", serverSchemaVersion, controller.signal)
    ).then(
      (schema) => {
        if (controller.signal.aborted) return;
        setWhole({ key: wholeKey, schema });
        setWholeError(null);
      },
      (err: Error) => {
        if (err.name !== "AbortError") setWholeError(err.message);
      },
    );
    return () => controller.abort();
  }, [looksUp, roleHeader, serverSchemaVersion, wholeKey]);
  const wholeSchema = whole !== null && whole.key === wholeKey ? whole.schema : null;
  const namesIn = useCallback(
    (text: string): readonly NamedObject[] =>
      wholeSchema !== null && model !== null ? graphqlNames(text, wholeSchema, model) : NO_NAMES,
    [wholeSchema, model],
  );
  const handedNames = useMemo(
    () =>
      handed && {
        seq: handed.seq,
        // Nothing left out of the selection: the query has nothing to bring in.
        names: !narrows
          ? NO_NAMES
          : wholeSchema !== null && model !== null
            ? namesIn(handed.query)
            : null,
      },
    [handed, narrows, wholeSchema, model, namesIn],
  );
  useBringDomains(handedNames);
  const outside = useOutsideNames(useMemo(() => namesIn(editorText), [namesIn, editorText]));
  const lookupError = modelError ?? wholeError;
  return { outside, lookupError };
}
