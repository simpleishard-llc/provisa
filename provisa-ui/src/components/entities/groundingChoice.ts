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
// identifier's kind, an attribute's name; a name and an alias take none), an attribute's
// survivorship rule and an alias text column's separator (amended 2026-12-03) -- as
// GroundingRolesFields edits it and the server takes it. Amended 2026-12-02: there is no surrogate
// role, and an integer key column is a grounding only as an authoritative key (amended 2026-12-03).

import {
  GROUNDING_ROLES,
  type GroundingRole,
  type GroundingRoleChoice,
  type IdentifierKind,
  type TermGrounding,
} from "../../api/entities";

/** A grounding's key among a term's groundings: its table and column. */
export const groundingKey = (g: { table_id: number; column_name: string }) =>
  `${g.table_id}.${g.column_name}`;

/** The choice a grounding starts at: its confirmed role, or (``suggest``) the suggested one, if
 * any. A foreign key takes no role. */
export function initialChoice(g: TermGrounding, suggest: boolean): GroundingRoleChoice | null {
  if (g.references !== null) return null;
  if (g.role !== null)
    return {
      role: g.role,
      key_space: g.key_space,
      survivorship: g.survivorship,
      separator: g.separator,
    };
  return suggest && g.suggested !== null ? { survivorship: null, ...g.suggested } : null;
}

/** REQ-2281 (amended 2026-12-02, 2026-12-05): the roles grounding ``g`` is offered. An integer
 * key column (its table's key, declared or inferred) is offered only the authoritative key
 * (amended 2026-12-03): otherwise it locates its table's rows. A text key column is also offered
 * the authoritative key, and any other column never is. Another integer column is an attribute,
 * and an identifier only when the org declares a numeric code kind; never a name, nor an alias
 * (amended 2026-12-03: an alias column holds text or arrays of text). A value-kind column (typed
 * or named as a date, time, timestamp, number, etc., amended 2026-12-05) is an attribute; Name
 * and Alias are not offered, and Identifier only when the org declares an identifier kind. */
export function rolesFor(g: TermGrounding, kinds: IdentifierKind[]): GroundingRole[] {
  const key: GroundingRole[] = g.key ? ["key"] : [];
  if (g.integer) {
    if (g.key) return key;
    return GROUNDING_ROLES.filter(
      (r) => r === "attribute" || (r === "identifier" && kinds.some((k) => k.numeric)),
    );
  }
  if (g.value_kind) {
    return [
      ...GROUNDING_ROLES.filter(
        (r) => r === "attribute" || (r === "identifier" && kinds.length > 0),
      ),
      ...key,
    ];
  }
  return [...GROUNDING_ROLES.filter((r) => r !== "key"), ...key];
}

/** REQ-2281 (amended 2026-12-03): the kind of entity a set of choices makes -- keyed when one of
 * them is an authoritative key, else resolved. */
export function kindOf(choices: (GroundingRoleChoice | null)[]): "resolved" | "keyed" {
  return choices.some((c) => c !== null && c.role === "key") ? "keyed" : "resolved";
}

/** The kinds an identifier of grounding ``g`` is chosen from: a numeric code kind only, for an
 * integer column. */
export function kindsFor(g: TermGrounding, kinds: IdentifierKind[]): IdentifierKind[] {
  return g.integer ? kinds.filter((k) => k.numeric) : kinds;
}

/** A kind name as typed, normalized as the server takes it: lowercase letters and digits, words
 * joined by single underscores (groundings.KIND_FORM). */
export function normalizeKind(typed: string): string {
  return typed
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "_")
    .replace(/^_+|_+$/g, "");
}

/** Levenshtein distance between two strings. */
function distance(a: string, b: string): number {
  let prev = Array.from({ length: b.length + 1 }, (_, j) => j);
  for (let i = 1; i <= a.length; i++) {
    const cur = [i];
    for (let j = 1; j <= b.length; j++) {
      cur[j] = Math.min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1));
    }
    prev = cur;
  }
  return prev[b.length];
}

/** How near kind ``k`` is to normalized text ``typed``: 0 for a kind that holds it, else its edit
 * distance to the nearer of its id and its normalized label; lower is nearer. */
function nearness(k: IdentifierKind, typed: string): number {
  const label = normalizeKind(k.label);
  if (k.id.includes(typed) || label.includes(typed)) return 0;
  return Math.min(distance(k.id, typed), distance(label, typed));
}

/** The kinds offered for ``typed``: every kind when nothing is typed, else the near matches,
 * nearest first -- those holding the typed text or within a third of its length in edits. */
export function nearKinds(kinds: IdentifierKind[], typed: string): IdentifierKind[] {
  const norm = normalizeKind(typed);
  if (norm === "") return kinds;
  const bound = Math.max(1, Math.floor(norm.length / 3));
  return kinds
    .map((k) => ({ k, n: nearness(k, norm) }))
    .filter(({ n }) => n <= bound)
    .sort((a, b) => a.n - b.n || a.k.id.localeCompare(b.k.id))
    .map(({ k }) => k);
}

/** The choice for role ``role`` of grounding ``g``: the key space and rule the role takes. */
export function choiceFor(g: TermGrounding, role: GroundingRole): GroundingRoleChoice {
  switch (role) {
    case "name":
    case "key":
      return { role, key_space: null, survivorship: null };
    case "alias":
      return { role, key_space: null, survivorship: null, separator: null };
    case "identifier":
      return {
        role,
        key_space: g.suggested?.role === "identifier" ? g.suggested.key_space : null,
        survivorship: null,
      };
    case "attribute":
      return { role, key_space: g.column_name, survivorship: "most_complete" };
  }
}

/** A choice as the server takes it: a name and an alias have no key space, and only an alias
 * states a separator -- a literal, kept as typed; an empty one states none. */
export function cleanChoice(c: GroundingRoleChoice): GroundingRoleChoice {
  const key = c.key_space === null || c.key_space.trim() === "" ? null : c.key_space.trim();
  const separator = c.separator === undefined || c.separator === "" ? null : c.separator;
  return {
    role: c.role,
    key_space: c.role === "name" || c.role === "alias" || c.role === "key" ? null : key,
    survivorship: c.role === "attribute" ? (c.survivorship ?? null) : null,
    separator: c.role === "alias" ? separator : null,
  };
}

/** Whether two choices confirm the same thing. */
export function sameChoice(a: GroundingRoleChoice | null, b: GroundingRoleChoice | null): boolean {
  if (a === null || b === null) return a === b;
  const x = cleanChoice(a);
  const y = cleanChoice(b);
  return (
    x.role === y.role &&
    x.key_space === y.key_space &&
    x.survivorship === y.survivorship &&
    x.separator === y.separator
  );
}
