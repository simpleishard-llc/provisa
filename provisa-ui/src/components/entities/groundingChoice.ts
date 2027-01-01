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
// identifier's kind; a name and an alias take none) and an alias text column's separator (amended
// 2026-12-03) -- as GroundingRolesFields edits it and the server takes it. Amended 2026-12-02:
// there is no surrogate role, and an integer key column is a grounding only as an authoritative key
// (amended 2026-12-03). Amended 2026-12-07 (ATTRIBUTES FROM THE TERM): no grounding is an
// attribute; an entity's attributes come from its term. Amended 2026-12-27 (ATTRIBUTE IS A CHOICE):
// a column the entity's Classes hold as an attribute is offered Attribute -- its value kept, not
// matched --, what it is until decided otherwise.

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

/** REQ-2281 (amended 2026-12-08, NOT A SOURCE IS KEPT): the choice of a grounding nobody has
 * decided on, apart from Not a source (``null``), which withdraws it. */
export const UNDECIDED = "undecided";

/** REQ-2281 (amended 2026-12-27, ATTRIBUTE IS A CHOICE): the choice of a column whose value is
 * kept and matched with nothing. */
export const ATTRIBUTE = "attribute";

/** The choice Attribute as the server takes it. */
export const ATTRIBUTE_CHOICE = { role: ATTRIBUTE, key_space: null, separator: null } as const;

/** A grounding's choice as the role picker holds it: a role, Leave out (``null``), Attribute, or
 * undecided. */
export type GroundingChoice = GroundingRoleChoice | null | typeof ATTRIBUTE | typeof UNDECIDED;

/** Whether no person has decided on grounding ``g``: no role confirmed and not left out. A foreign
 * key takes no role. */
const isOpen = (g: TermGrounding): boolean =>
  g.references === null && g.role === null && g.not_a_source !== "withdrawn";

/** Whether grounding ``g`` is an attribute as it stands: one the entity's Classes hold, which
 * nobody has decided otherwise. */
export const isAttribute = (g: TermGrounding): boolean => g.attribute && isOpen(g);

/** Whether grounding ``g`` is undecided: nobody has decided on it, and it is no attribute. */
export const isUndecided = (g: TermGrounding): boolean => !g.attribute && isOpen(g);

/** The choice a grounding starts at: its confirmed role; else Not a source once withdrawn, ahead
 * of any suggestion, so a withdrawal is never re-grounded (REQ-2281, amended 2026-12-08); else
 * (``suggest``) the suggested role, if any; else Attribute where the entity's Classes hold the
 * column as one, and undecided where they do not. A foreign key takes no role. */
export function initialChoice(g: TermGrounding, suggest: boolean): GroundingChoice {
  if (g.references !== null) return null;
  if (g.role !== null) return { role: g.role, key_space: g.key_space, separator: g.separator };
  if (g.not_a_source === "withdrawn") return null;
  if (suggest && g.suggested !== null) return { ...g.suggested };
  return g.attribute ? ATTRIBUTE : UNDECIDED;
}

/** The role a choice confirms: none for Leave out, Attribute and undecided. */
export function roleChoice(c: GroundingChoice): GroundingRoleChoice | null {
  return c === UNDECIDED || c === ATTRIBUTE ? null : c;
}

/** REQ-2281 (amended 2026-12-02, 2026-12-05, 2026-12-10): the roles grounding ``g`` is offered.
 * An integer key column (its table's key, declared or inferred) is offered only the authoritative
 * key (amended 2026-12-03): otherwise it locates its table's rows. A text key column is also
 * offered the authoritative key, and any other column never is. Another integer column is an
 * identifier only when the org declares a numeric code kind; never a name, nor an alias (amended
 * 2026-12-03: an alias column holds text or arrays of text). Any other column that does not hold
 * text -- a number, date, time, timestamp or boolean column (amended 2026-12-10) -- takes no role
 * but the authoritative key of its table, and is never offered Identifier. A text column named as
 * a value (amended 2026-12-05) is offered no Name or Alias, and Identifier only when the org
 * declares an identifier kind. No column is offered an attribute (amended 2026-12-07): an
 * entity's attributes come from its term. */
export function rolesFor(g: TermGrounding, kinds: IdentifierKind[]): GroundingRole[] {
  const key: GroundingRole[] = g.key ? ["key"] : [];
  if (g.integer) {
    if (g.key) return key;
    return kinds.some((k) => k.numeric) ? ["identifier"] : [];
  }
  if (!g.text) return key;
  if (g.value_kind) {
    return [...(kinds.length > 0 ? (["identifier"] as GroundingRole[]) : []), ...key];
  }
  return [...GROUNDING_ROLES.filter((r) => r !== "key"), ...key];
}

/** REQ-2281 (amended 2026-12-10, ONLY COLUMNS THAT TAKE A ROLE): the groundings Make an entity
 * lists -- those that can take a role (:func:`rolesFor`). A foreign key is not listed: the
 * entity's page shows it under Referenced by. */
export function listedGroundings(
  groundings: TermGrounding[],
  kinds: IdentifierKind[],
): TermGrounding[] {
  return groundings.filter((g) => g.references === null && rolesFor(g, kinds).length > 0);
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

/** The choice for role ``role`` of grounding ``g``: the key space the role takes. */
export function choiceFor(g: TermGrounding, role: GroundingRole): GroundingRoleChoice {
  switch (role) {
    case "name":
    case "key":
      return { role, key_space: null };
    case "alias":
      return { role, key_space: null, separator: null };
    case "identifier":
      return {
        role,
        key_space: g.suggested?.role === "identifier" ? g.suggested.key_space : null,
      };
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
    separator: c.role === "alias" ? separator : null,
  };
}

/** Whether two choices are the same: the same role confirmed, both Leave out, both
 * Attribute, or both undecided. */
export function sameChoice(a: GroundingChoice, b: GroundingChoice): boolean {
  if (a === null || b === null || typeof a === "string" || typeof b === "string") return a === b;
  const x = cleanChoice(a);
  const y = cleanChoice(b);
  return x.role === y.role && x.key_space === y.key_space && x.separator === y.separator;
}
