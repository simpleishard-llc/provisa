// Copyright (c) 2026 Kenneth Stott
// Canary: 451a4053-c7c7-4584-b873-c6a508ef88aa
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-295: whether a Neo4j source is reached over HTTPS, saved as its `use_https` federation hint
// beside its host and port. Its login is sent on every read, so the tick has to reach the server.

import { hintKey } from "./descriptor";

export const NEO4J = "neo4j";
// REQ-2114: the hint key is the descriptor's (provisa/api/admin/source_types.py).
const USE_HTTPS = hintKey(NEO4J, "use_https");

/** The hints a form saves: those the source holds that the form does not show (`heldJson`, null
 *  for a new source), and HTTPS when it is ticked. */
export function neo4jHints(
  fields: Record<string, string>,
  heldJson: string | null,
): Record<string, string> {
  const hints = heldJson ? (JSON.parse(heldJson) as Record<string, string>) : {};
  delete hints[USE_HTTPS];
  return fields[USE_HTTPS] === "true" ? { ...hints, [USE_HTTPS]: "true" } : hints;
}

/** A saved source's hints into the form's fields. */
export function neo4jFields(hints: Record<string, string> | null): Record<string, string> {
  return hints?.[USE_HTTPS]?.toLowerCase() === "true" ? { [USE_HTTPS]: "true" } : {};
}
