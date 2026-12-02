// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 3b8d1f5a-6c2e-4a97-b0d4-e7a9c5f13b62
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-01): how the Entities page names an entity's groundings.

import type { TFunction } from "i18next";
import type { TermGrounding } from "../../api/entities";

/** A grounding's place, as the canonical setting names it: domain.table.column. */
export const placeOf = (g: { domain_id: string; table_name: string; column_name: string }) =>
  `${g.domain_id}.${g.table_name}.${g.column_name}`;

/** The identifier kinds of an entity's identifier groundings, each once, in name order. */
export function identifierKinds(groundings: TermGrounding[]): string[] {
  return [
    ...new Set(
      groundings.flatMap((g) => (g.role === "identifier" && g.key_space ? [g.key_space] : [])),
    ),
  ].sort();
}

/** REQ-2374: a blocking key in words: ``prefix:<n>``, ``identifier_prefix:<kind>:<n>``, or a
 * name key (phonetic, first_token, last_token). */
export function blockingKeyLabel(key: string, t: TFunction): string {
  const [head, ...rest] = key.split(":");
  if (head === "prefix") return t("entitiesPage.blockingKey.prefix", { n: rest[0] });
  if (head === "identifier_prefix")
    return t("entitiesPage.blockingKey.identifierPrefix", {
      kind: rest.slice(0, -1).join(":"),
      n: rest[rest.length - 1],
    });
  return t(`entitiesPage.blockingKey.${head}`);
}
