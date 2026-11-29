// Copyright (c) 2026 Kenneth Stott
// Canary: a274d301-e0b5-4bd1-b592-3636142ba21a
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-194, REQ-627: a table served in a Hasura preset is read by its custom root fields, each
// under the exact name set. The form refuses what the server refuses of a name on its own (not a
// GraphQL name, one name for both); a name another table is served under is refused by the
// server on save, naming that table.

import type { RootFields } from "../../types/admin";

/** The custom root fields, in the order the form shows them. */
export const ROOT_FIELD_KINDS = ["selectByPk", "selectAggregate"] as const;
export type RootFieldKind = (typeof ROOT_FIELD_KINDS)[number];

/** A GraphQL name (the spec's Name); one starting with `__` is reserved for introspection. */
const GRAPHQL_NAME = /^[_A-Za-z][_0-9A-Za-z]*$/;

/** The validation error key of one custom root field, or null when it is valid or not set. */
export function rootFieldError(fields: RootFields, kind: RootFieldKind): string | null {
  const name = fields[kind];
  if (name === null) return null;
  if (!GRAPHQL_NAME.test(name) || name.startsWith("__")) return "tableEditForm.rootFieldInvalid";
  const other = kind === "selectByPk" ? fields.selectAggregate : fields.selectByPk;
  if (other === name) return "tableEditForm.rootFieldSameName";
  return null;
}

/** True when every custom root field is valid (checked before save). */
export function rootFieldsValid(fields: RootFields): boolean {
  return ROOT_FIELD_KINDS.every((kind) => rootFieldError(fields, kind) === null);
}
