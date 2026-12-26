// Copyright (c) 2026 Kenneth Stott
// Canary: 16c49dd4-d90f-47f1-91ae-003e65869453
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { entityErdHref, entityRowHref } from "../../components/graph3d/nodeHref";
import { erdViewHref } from "../../lib/entityHref";

/** REQ-2459: where a link to the Map tab, which the ERD took the place of, leads: the record it named
 * (`of`, `row`), on its entity's Records tab; else the ERD in its Entities view, narrowed to the
 * entity the map was on (`focus`), with the panel of the one picked (`of`) open. Null for any other
 * address. */
export function mapTabHref(params: URLSearchParams): string | null {
  if (params.get("tab") !== "map") return null;
  const focus = params.get("focus");
  const of = params.get("of");
  const row = params.get("row");
  if (of !== null && row !== null) return entityRowHref(of, row);
  if (of === null)
    return focus === null ? erdViewHref("entities", { view: "entities" }) : entityErdHref(focus);
  return erdViewHref("entities", {
    view: "entities",
    ...(focus === null ? {} : { entities: [focus] }),
    entity: of,
  });
}
