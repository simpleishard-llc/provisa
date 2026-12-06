// Copyright (c) 2026 Kenneth Stott
// Canary: 546f16ae-8841-42d7-8b28-d2b20d209b6c
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useSearchParams } from "react-router-dom";
import { Stack } from "@mantine/core";
import { EntityMap } from "../../components/graph3d/OntologyGraph";

/** REQ-2281 (amended 2026-12-03): the map tab, opened on the entity the address names (?focus=,
 * as an entity term's link in the ontology graph opens it), every entity otherwise. It is the
 * Entities page's embedded work surface (REQ-2277 rule 1, lib/workSurfaces.ts): the ontology graph
 * flipped, so the page around it keeps the standard anatomy. */
export function EntityMapTab() {
  const [params] = useSearchParams();
  return (
    <Stack mt="md" style={{ flex: 1, minHeight: 0 }} data-testid="entities-map">
      <EntityMap focus={params.get("focus")} />
    </Stack>
  );
}
