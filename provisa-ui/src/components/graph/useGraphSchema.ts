// Copyright (c) 2026 Kenneth Stott
// Canary: 9f3b6e2a-71c4-4d58-b0e9-2a6c8d14f573
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The graph page's schema (/data/graph-schema), read for the acting role and read again each time
// the model it was read from changes.

import { useEffect, useRef, useState } from "react";
import { onModelReread } from "../../apolloClient";
import type { SchemaNodeLabel, SchemaRel } from "./graph-schema-types";
import { refusalOf } from "./sparql";

/** A node label's schema clusters, by label and by domain-qualified label. */
export type ClusterMap = Record<
  string,
  { scl1: number | null; scl2: number | null; scl3: number | null }
>;

/** How many times the model changed, or may have (a write ended, the schema version advanced),
 * since the page was shown: what is read from the model is read again on each. */
export function useModelReread(): number {
  const [modelReread, setModelReread] = useState(0);
  useEffect(() => onModelReread(() => setModelReread((n) => n + 1)), []);
  return modelReread;
}

export function useGraphSchema(roleHeader: string | undefined, modelReread: number) {
  const [schemaNodeLabels, setSchemaNodeLabels] = useState<SchemaNodeLabel[]>([]);
  const [schemaRels, setSchemaRels] = useState<SchemaRel[]>([]);
  const [schemaLoading, setSchemaLoading] = useState(true);
  // Why /data/graph-schema gave no schema (a refused request, or none reached); null when it did.
  const [schemaError, setSchemaError] = useState<string | null>(null);
  const clusterMapRef = useRef<ClusterMap>({});

  // Fetch schema via the dedicated graph-schema endpoint when the role changes, and again when the
  // model changes (an alias saved here or on another page). The SPARQL view reads it too: its
  // labels' domains are where a drop's path may go (REQ-2135).
  const schemaRoleRef = useRef<string | undefined | null>(null);
  useEffect(() => {
    // A role's first read is loading; a reread keeps the schema on screen until the new one lands.
    if (schemaRoleRef.current !== roleHeader) setSchemaLoading(true);
    schemaRoleRef.current = roleHeader;
    let cancelled = false;
    const headers: Record<string, string> = {};
    if (roleHeader) headers["X-Provisa-Role"] = roleHeader;
    fetch("/data/graph-schema", { headers })
      .then(async (r) => {
        // A refused request's body is its error, never a schema.
        if (!r.ok) throw new Error(refusalOf(await r.text()));
        return r.json();
      })
      .then((data) => {
        if (cancelled) return;
        const nodeLabels: SchemaNodeLabel[] = (data.node_labels ?? []).map(
          (n: {
            label: string;
            domain_label: string | null;
            domain_id: string | null;
            system_domain: boolean;
            table_label: string;
            table_id: number;
            properties: string[];
            pk_columns: string[];
            id_column?: string;
            native_filter_columns?: { name: string; type: string }[];
            property_types?: Record<string, string>;
            scl1?: number | null;
            scl2?: number | null;
            scl3?: number | null;
          }) => ({
            domainLabel: n.domain_label ?? null,
            domainId: n.domain_id ?? null,
            systemDomain: n.system_domain,
            tableLabel: n.table_label,
            tableId: n.table_id,
            properties: n.properties ?? [],
            pkColumns: n.pk_columns ?? [],
            idColumn: n.id_column ?? null,
            nativeFilterColumns: n.native_filter_columns ?? [],
            propertyTypes: n.property_types ?? {},
            scl1: n.scl1 ?? null,
            scl2: n.scl2 ?? null,
            scl3: n.scl3 ?? null,
          }),
        );
        const seenRel = new Set<string>();
        const rels: SchemaRel[] = (data.relationship_types ?? [])
          .filter((r: { type: string; source: string; target: string }) => {
            const key = `${r.type}::${r.source ?? ""}→${r.target ?? ""}`;
            if (seenRel.has(key)) return false;
            seenRel.add(key);
            return true;
          })
          .map(
            (r: {
              type: string;
              source: string;
              target: string;
              properties?: string[];
              join: string;
              constant_source: boolean;
            }) => ({
              type: r.type,
              source: r.source ?? "",
              target: r.target ?? "",
              properties: r.properties ?? [],
              join: r.join,
              constantSource: r.constant_source,
            }),
          );
        const seen = new Set<string>();
        const uniqueNodeLabels = nodeLabels.filter((n) => {
          const key = n.domainLabel ? `${n.domainLabel}:${n.tableLabel}` : n.tableLabel;
          if (seen.has(key)) return false;
          seen.add(key);
          return true;
        });
        const newClusterMap: ClusterMap = {};
        for (const node of uniqueNodeLabels) {
          const entry = { scl1: node.scl1, scl2: node.scl2, scl3: node.scl3 };
          newClusterMap[node.tableLabel] = entry;
          if (node.domainLabel) newClusterMap[`${node.domainLabel}:${node.tableLabel}`] = entry;
        }
        clusterMapRef.current = newClusterMap;
        setSchemaNodeLabels(uniqueNodeLabels);
        setSchemaRels(rels.sort((a, b) => a.type.localeCompare(b.type)));
        setSchemaError(null);
      })
      .catch((e: unknown) => {
        if (cancelled) return;
        setSchemaNodeLabels([]);
        setSchemaRels([]);
        setSchemaError(e instanceof Error ? e.message : String(e));
      })
      .finally(() => !cancelled && setSchemaLoading(false));
    // A newer read (another role, a later model change) answers instead of this one.
    return () => {
      cancelled = true;
    };
  }, [roleHeader, modelReread]);

  return { schemaNodeLabels, schemaRels, schemaLoading, schemaError, clusterMapRef };
}
