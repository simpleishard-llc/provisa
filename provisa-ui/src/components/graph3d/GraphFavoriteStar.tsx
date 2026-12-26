// Copyright (c) 2026 Kenneth Stott
// Canary: 48b923d8-d7a9-4f61-9e80-c48633077cb2
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2425: the star beside a full or expanded graph's 2D/3D switch: it keeps the graph as it
// stands -- its settings and its focus -- as a diagram in the person's favorites.

import { useTranslation } from "react-i18next";
import type { GraphDiagramState } from "../../api/favorites";
import { useDomainFilter } from "../../context/DomainFilterContext";
import type { GraphKey } from "../../pages/tables/profile3d/graphSettings";
import { FavoriteButton } from "../FavoriteButton";
import { graphDiagramId } from "./expandedGraph";

/** What each kind of graph is called where nothing it is focused on names it. */
const OWN_NAMES: Record<string, string> = {
  ontology: "graph3d.ontologyTitle",
  "term-graph": "graph3d.ontologyTitle",
  "product-map": "graph3d.productMap",
  "product-graph": "graph3d.productMap",
};

export function GraphFavoriteStar({
  graph,
  focused,
  empty,
  state,
  testId,
}: {
  graph: GraphKey;
  /** The names of what the graph is focused on, the name suggested; none for the graph's own. */
  focused: string;
  /** Nothing is drawn: there is nothing to keep. */
  empty: boolean;
  state: Omit<GraphDiagramState, "tickedDomains">;
  testId: string;
}) {
  const { t } = useTranslation();
  const { checkedDomains } = useDomainFilter();
  return (
    <FavoriteButton
      label={focused || t(OWN_NAMES[graph.kind])}
      target={() => ({
        kind: "diagram",
        objectId: graphDiagramId(graph),
        state: { ...state, tickedDomains: [...checkedDomains] },
      })}
      disabled={empty}
      data-testid={`${testId}-favorite`}
    />
  );
}
