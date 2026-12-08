// Copyright (c) 2026 Kenneth Stott
// Canary: 3c9e7a12-58d4-4b0f-9e21-a6d47f0c83b5
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// What a term needs a curator to look at (REQ-2146): the server's findings, each of a kind, which
// names its chip and its fix. A term with any finding is To review; a plain draft is not one.

import type { ComboboxData } from "@mantine/core";
import type { TFunction } from "i18next";
import {
  bindGlossaryTermValue,
  unbindGlossaryTermValue,
  type GlossaryFinding,
  type GlossaryTermSummary,
} from "../../api/glossary";
import type { FindingFix } from "../lifecycle/ToReview";

export const toReview = (term: Pick<GlossaryTermSummary, "findings">): boolean => term.findings > 0;

/** The table names in an unlinked_tables finding's ``tables`` (``source.schema.table, …``): what
 * the Relationships page's search finds them by. */
export const tableNames = (tables: string): string =>
  tables
    .split(", ")
    .map((t) => t.slice(t.lastIndexOf(".") + 1))
    .join(" ");

/** The domains the steward is working in (the navbar's selection, where one is made) that the options offer. */
export function defaultFindDomains(
  viewDomains: ReadonlySet<string> | null,
  options: ComboboxData,
): string[] {
  if (!viewDomains) return [];
  return [...viewDomains].filter((d) =>
    options.some((o) => (typeof o === "string" ? o : "value" in o && o.value) === d),
  );
}

/** REQ-2385: a value finding's fix. Accepting an antonym_value suggestion writes the ordinary
 * value ref; an orphaned_value_ref is unbound. ``act`` runs it and reads the term again. */
export function valueFindingFix(
  f: GlossaryFinding,
  termId: number,
  act: (fn: () => Promise<void>) => Promise<void>,
  t: TFunction,
): FindingFix {
  const ref = {
    table_id: Number(f.params.table_id),
    column_name: f.params.column_name,
    value: f.params.value,
  };
  const accept = f.kind === "antonym_value";
  return {
    label: t(`glossaryTab.findingFix_${f.kind}`, { value: ref.value }),
    run: () =>
      void act(() =>
        accept ? bindGlossaryTermValue(termId, ref) : unbindGlossaryTermValue(termId, ref),
      ),
    testId: accept ? "glossary-finding-fix-bind-value" : "glossary-finding-fix-unbind-value",
  };
}
