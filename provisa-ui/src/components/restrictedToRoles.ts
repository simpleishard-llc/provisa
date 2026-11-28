// Copyright (c) 2026 Kenneth Stott
// Canary: 3f6c1d2e-8b4a-4e7f-9c21-5a0d7e6b4c18
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2365: the roles a column restriction admits by inheritance. A restriction naming a role admits
// every role that inherits from it (security/inheritance.py: a union up the chain), so a restriction
// entry admits, beyond the roles it names, every role whose ancestors include all of them.

import { grantParts } from "../lib/grants";

/** A role as far as its place in the inheritance tree: its id and the roles it inherits from. A
 *  role whose definition the caller is not shown has no parents listed and is placed under none. */
export interface RoleNode {
  id: string;
  parents?: readonly string[];
}

/** Each role's ancestors, transitively. */
function ancestorsOf(roles: readonly RoleNode[]): Map<string, Set<string>> {
  // A role shown without its definition (lib/roles.ts detailsHidden) has no parents listed: it is
  // placed under none, as the RoleNode contract says.
  const parentsOf = new Map(roles.map((r) => [r.id, r.parents ?? []]));
  const found = new Map<string, Set<string>>();
  const visit = (id: string, seen: Set<string>): Set<string> => {
    const known = found.get(id);
    if (known) return known;
    const out = new Set<string>();
    // A cycle is refused by the server (a role cannot be its own ancestor); `seen` only stops a walk.
    seen.add(id);
    // A parent the caller is not shown is not in the list: its own ancestors are unknown, so none.
    for (const parent of parentsOf.get(id) ?? []) {
      out.add(parent);
      if (!seen.has(parent)) for (const a of visit(parent, seen)) out.add(a);
    }
    found.set(id, out);
    return out;
  };
  for (const r of roles) visit(r.id, new Set());
  return found;
}

/** The roles `entry` admits by inheritance: every role, other than the ones the entry names,
 *  whose ancestors include each role the entry names. In the roles list's order. */
export function inheritingRoles(entry: string, roles: readonly RoleNode[]): string[] {
  const parts = grantParts(entry);
  const ancestors = ancestorsOf(roles);
  return roles
    .map((r) => r.id)
    .filter((id) => {
      if (parts.includes(id)) return false;
      const up = ancestors.get(id);
      return up !== undefined && parts.every((p) => up.has(p));
    });
}
