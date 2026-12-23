// Copyright (c) 2026 Kenneth Stott
// Canary: 0e6eaeba-20e4-44f5-8d49-2310bd5a9304
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { buildClientSchema, type GraphQLSchema } from "graphql";
import { serverMessage } from "../i18n/serverMessage";
import { storageKey } from "../lib/browserStorage";

/**
 * The introspected schema of each role set and domain set, for this page load, keyed as browser
 * storage would key it (per control plane and org). Kept in memory, never in browser storage: one
 * org's schema for many roles and domains is larger than the storage quota.
 */
export const introspectedSchemas = new Map<string, GraphQLSchema>();

/** ``roles``' schema of ``domain`` (comma-separated; "" for the whole of it) at ``version``: kept
 * once read, while the server serves that version. */
export async function introspect(
  roles: string,
  domain: string,
  version: number,
  signal: AbortSignal,
): Promise<GraphQLSchema> {
  const key = introspectionKey(roles, domain, version);
  const query = domain ? `?domain=${encodeURIComponent(domain)}` : "";
  const json = await fetch(`/data/introspection${query}`, {
    headers: { "X-Provisa-Role": roles },
    signal,
  }).then((r) => r.json());
  if (!json.data) throw new Error(serverMessage(json, "Schema unavailable"));
  const schema = buildClientSchema(json.data);
  // Two schemas kept for this control plane and org: the selection's and the whole one its names
  // are looked up in. Those of another selection, role or schema version go.
  const scope = storageKey("introspection:", { session: true });
  const whole = introspectionKey(roles, "", version);
  for (const k of [...introspectedSchemas.keys()])
    if (k.startsWith(scope) && (domain === "" ? !k.endsWith(`:${version}`) : k !== whole))
      introspectedSchemas.delete(k);
  introspectedSchemas.set(key, schema);
  return schema;
}

export const introspectionKey = (roles: string, domain: string, version: number) =>
  storageKey(`introspection:${roles}:${domain}:${version}`, { session: true });
