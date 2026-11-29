// Copyright (c) 2026 Kenneth Stott
// Canary: e6781a36-34b2-45af-ba15-6914cf324021
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2078: the derived roles' rows in the roles list, as its detail reads them
// (REQ-2277 rule 9: a derived role is open only while the list shows its row).

import type { DeclaredDerivedRole as DerivedRole } from "../../api/admin";
import { derivedId } from "../../components/list/useDetailParam";
import type { TFunction } from "i18next";
import { SEPARATOR } from "../../hooks/useDerivedRoles";
import { derivedRoleMatches } from "./roleRowTexts";

/** A row of the derived roles in the roles list: a parent, or one of its value roles. */
export interface DerivedItem {
  /** Its `derived` id (derivedId). */
  id: string;
  /** As its row shows it. */
  name: string;
  role: DerivedRole;
}

/** Every derived role's rows: each parent, then its value roles. */
export function derivedItems(roles: readonly DerivedRole[]): DerivedItem[] {
  return roles.flatMap((d) => [
    { id: derivedId(d.attribute, null), name: d.attribute, role: d },
    ...d.values.map((v) => ({
      id: derivedId(d.attribute, v),
      name: `${d.attribute}${SEPARATOR}${v}`,
      role: d,
    })),
  ]);
}

/** A row of the derived roles in the roles list: a parent (value null), or one of its value roles. */
export type DerivedListRow = { d: DerivedRole; value: string | null };

/**
 * The list rows of the derived roles that match ``search``: each parent, then its value roles.
 * REQ-2367: the Roles list pages them with its plain roles, as one list under one pager.
 */
export function derivedListRows(
  roles: readonly DerivedRole[],
  search: string,
  t: TFunction,
): DerivedListRow[] {
  return roles
    .filter((d) => derivedRoleMatches(d, search, t))
    .flatMap((d) => [{ d, value: null }, ...d.values.map((value) => ({ d, value }))]);
}
