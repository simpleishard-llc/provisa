// Copyright (c) 2026 Kenneth Stott
// Canary: 86a32f48-eda3-4746-b7cb-09c65d8f22a0
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useEffect, useState } from "react";
import { onModelReread } from "../apolloClient";

/** A role's objects by the names each surface serves them under, with their domains: the
 * compiler's own, from /data/graph-schema, never derived here. Every domain the role reads, whatever
 * the navbar's selection. */
export interface ModelNames {
  rootFields: { domainId: string; tableName: string; field: string }[];
  commands: {
    domainId: string;
    name: string;
    /** The root type and field GraphQL calls it by; null where GraphQL does not offer it. */
    graphqlRoot: string | null;
    graphqlField: string | null;
    grpc: string | null;
  }[];
}

export async function fetchModelNames(role: string): Promise<ModelNames> {
  const resp = await fetch("/data/graph-schema", { headers: { "X-Provisa-Role": role } });
  if (!resp.ok) throw new Error(`HTTP ${resp.status}: ${await resp.text()}`);
  const body = (await resp.json()) as {
    root_fields: { domain_id: string; table_name: string; graphql_field: string }[];
    commands: {
      command: string;
      domain_id: string;
      graphql_root: string | null;
      graphql_field: string | null;
      names: { grpc: string | null };
    }[];
  };
  return {
    rootFields: body.root_fields.map((r) => ({
      domainId: r.domain_id,
      tableName: r.table_name,
      field: r.graphql_field,
    })),
    commands: body.commands.map((c) => ({
      domainId: c.domain_id,
      name: c.command,
      graphqlRoot: c.graphql_root,
      graphqlField: c.graphql_field,
      grpc: c.names.grpc,
    })),
  };
}

/** ``role``'s model names while ``active``, read again when the model changes: null until read, and
 * why when they could not be. */
export function useModelNames(
  role: string | null,
  active: boolean,
): { names: ModelNames | null; error: string | null } {
  const [reread, setReread] = useState(0);
  useEffect(() => onModelReread(() => setReread((n) => n + 1)), []);
  const [read, setRead] = useState<{
    role: string;
    names: ModelNames | null;
    error: string | null;
  } | null>(null);
  useEffect(() => {
    if (!active || role === null) return;
    let stale = false;
    fetchModelNames(role).then(
      (names) => !stale && setRead({ role, names, error: null }),
      (e: unknown) =>
        !stale && setRead({ role, names: null, error: e instanceof Error ? e.message : String(e) }),
    );
    return () => {
      stale = true;
    };
  }, [role, active, reread]);
  return read !== null && read.role === role ? read : { names: null, error: null };
}
