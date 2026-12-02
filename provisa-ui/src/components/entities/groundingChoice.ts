// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 9c4e2a68-7d1f-4b35-8e09-a3f6c2d1b574
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-01): a grounding's role choice -- the role, the key space it takes (an
// identifier's kind, a surrogate's key space, an attribute's name) and an attribute's survivorship
// rule -- as GroundingRolesFields edits it and the server takes it.

import type { GroundingRole, GroundingRoleChoice, TermGrounding } from "../../api/entities";

/** A grounding's key among a term's groundings: its table and column. */
export const groundingKey = (g: { table_id: number; column_name: string }) =>
  `${g.table_id}.${g.column_name}`;

/** The choice a grounding starts at: its confirmed role, or (``suggest``) the suggested one. */
export function initialChoice(g: TermGrounding, suggest: boolean): GroundingRoleChoice | null {
  if (g.role !== null)
    return { role: g.role, key_space: g.key_space, survivorship: g.survivorship };
  return suggest ? { survivorship: null, ...g.suggested } : null;
}

/** The choice for role ``role`` of grounding ``g``: the key space and rule the role takes. */
export function choiceFor(g: TermGrounding, role: GroundingRole): GroundingRoleChoice {
  switch (role) {
    case "name":
      return { role, key_space: null, survivorship: null };
    case "identifier":
      return {
        role,
        key_space: g.suggested.role === "identifier" ? g.suggested.key_space : "",
        survivorship: null,
      };
    case "surrogate":
      return { role, key_space: `${g.table_name}.${g.column_name}`, survivorship: null };
    case "attribute":
      return { role, key_space: g.column_name, survivorship: "most_complete" };
  }
}

/** A choice as the server takes it: a surrogate's blank key space is its own column's. */
export function cleanChoice(c: GroundingRoleChoice): GroundingRoleChoice {
  const key = c.key_space === null || c.key_space.trim() === "" ? null : c.key_space.trim();
  return {
    role: c.role,
    key_space: c.role === "name" ? null : key,
    survivorship: c.role === "attribute" ? (c.survivorship ?? null) : null,
  };
}

/** Whether two choices confirm the same thing. */
export function sameChoice(a: GroundingRoleChoice | null, b: GroundingRoleChoice | null): boolean {
  if (a === null || b === null) return a === b;
  const x = cleanChoice(a);
  const y = cleanChoice(b);
  return x.role === y.role && x.key_space === y.key_space && x.survivorship === y.survivorship;
}
