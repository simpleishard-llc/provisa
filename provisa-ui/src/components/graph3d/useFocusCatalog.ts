// Copyright (c) 2026 Kenneth Stott
// Canary: 3b8e6f21-9c47-4d05-a2e3-71f4c0d9b58a
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The ontology graph's Focus filter chooses from every term and data product the role may read,
// not only those of the neighbourhood drawn (maintainer, 2026-12-04): read as the user, within the
// navbar's domains (REQ-2376: a listing is a wildcard), afresh when Polly changes the glossary.

import { useEffect, useState } from "react";
import { useAuth } from "../../context/AuthContext";
import {
  dataGraphql,
  metaReader,
  operation,
  rootField,
  type MetaReader,
} from "../../api/metaGraph";
import { useViewDomains } from "../../lib/viewDomains";
import { inDomains, productNode, termKept, termNode } from "./ontologyData";
import type { GraphNode } from "./graphModel";

/** The Focus filter's choices: every term and data product the role may read, named. REQ-2376: a
 * listing is a wildcard, so it reaches only those in ``domains`` (the navbar's; none, every one),
 * an enterprise-wide term in all of them. The products are left out when the role cannot read
 * them; null when it cannot read the terms. */
export function focusCatalogQuery(m: MetaReader, domains: string[]): string | null {
  const terms = rootField(
    m,
    "_terms",
    { fields: ["id", "name"] },
    termKept({ domains, hiddenStatuses: [] }),
  );
  if (terms === null) return null;
  const products = rootField(m, "data_products", { fields: ["id", "name"] }, inDomains(domains));
  return operation("FocusCatalog", products === null ? [terms] : [terms, products]);
}

/** What the Focus filter's catalog read answers. */
export interface FocusCatalogRows {
  _terms: { id: number; name: string }[];
  data_products?: { id: string; name: string }[];
}

/** The catalog read as the Focus filter's options, by node id. */
export const focusCatalogOptions = (rows: FocusCatalogRows): FocusOption[] => [
  ...rows._terms.map((t) => ({ value: termNode(t.id), label: t.name })),
  ...(rows.data_products ?? []).map((p) => ({ value: productNode(p.id), label: p.name })),
];

/** A Focus filter choice: a term's or a product's node id, and its name. */
export interface FocusOption {
  value: string;
  label: string;
}

/** What the catalog read came to: its options once read (null until then), or why it failed. */
export interface FocusCatalog {
  options: FocusOption[] | null;
  error: string | null;
}

/** The Focus filter's choices, read once ``enabled``. A role that cannot read the terms may focus
 * on none beyond what its graph read. */
export function useFocusCatalog(enabled: boolean): FocusCatalog {
  const { actingRoles } = useAuth();
  const within = useViewDomains();
  const domainsKey = within === null ? "" : [...within].sort().join("\n");
  const [changes, setChanges] = useState(0);
  const [catalog, setCatalog] = useState<FocusCatalog>({ options: null, error: null });
  useEffect(() => {
    const changed = () => setChanges((n) => n + 1);
    window.addEventListener("provisa:glossary-changed", changed);
    return () => window.removeEventListener("provisa:glossary-changed", changed);
  }, []);
  useEffect(() => {
    if (!enabled || actingRoles === null) return;
    let cancelled = false;
    const domains = domainsKey === "" ? [] : domainsKey.split("\n");
    metaReader(actingRoles)
      .then(async (m) => {
        const q = focusCatalogQuery(m, domains);
        return q === null
          ? []
          : focusCatalogOptions(await dataGraphql<FocusCatalogRows>(q, {}, actingRoles));
      })
      .then(
        (options) => !cancelled && setCatalog({ options, error: null }),
        (e: unknown) =>
          !cancelled &&
          setCatalog({ options: null, error: e instanceof Error ? e.message : String(e) }),
      );
    return () => {
      cancelled = true;
    };
  }, [enabled, actingRoles, domainsKey, changes]);
  return catalog;
}

/** The Focus filter's options: the catalog's (none while it is read, or where the view offers no
 * Focus filter), with the terms and products of ``nodes`` (those read for the graph, whatever the
 * navbar's domains), by name. */
export function focusOptions(
  catalog: FocusOption[] | null | undefined,
  nodes: readonly GraphNode[],
): FocusOption[] {
  const read = nodes
    .filter((n) => n.type === "product" || n.type === "term")
    .map((n) => [n.id, { value: n.id, label: n.label }] as const);
  return [
    ...new Map([...(catalog ?? []).map((o) => [o.value, o] as const), ...read]).values(),
  ].sort((a, b) => a.label.localeCompare(b.label));
}
