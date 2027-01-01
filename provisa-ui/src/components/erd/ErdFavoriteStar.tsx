// Copyright (c) 2026 Kenneth Stott
// Canary: bead55a7-3ebe-46ed-b8e3-f17f257678c4
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2425: the star by an ERD's Layout menu: it keeps the page as it stands -- the diagram's
// arrangement and the page's settings -- as a diagram in the person's favorites.

import { useTranslation } from "react-i18next";
import type { ErdDiagramState } from "../../api/erdLayouts";
import type { ErdPage } from "../../api/favorites";
import { useDomainFilter } from "../../context/DomainFilterContext";
import { FavoriteButton } from "../FavoriteButton";
import type { DiagramSettings } from "./erd-saved-layout";
import { useErdParameterized } from "./useErdOptions";

const PAGE_NAMES: Record<ErdPage, string> = {
  tables: "navBar.tables",
  relationships: "navBar.relationships",
  views: "navBar.itemViews",
  schema: "navBar.itemSchema",
  entities: "navBar.itemEntities",
};

export function ErdFavoriteStar({
  page,
  filter = "",
  panel = null,
  showWithdrawn,
  empty,
  diagramState,
}: {
  page: ErdPage;
  /** The ERD's own filter; the name suggested, when there is one. */
  filter?: string;
  panel?: ErdDiagramState["panel"];
  showWithdrawn: boolean;
  /** No table is drawn: there is nothing to keep. */
  empty: boolean;
  /** Reads the diagram as it stands, null while it is not drawn (useErdSavedLayouts). */
  diagramState: (settings: DiagramSettings) => ErdDiagramState | null;
}) {
  const { t } = useTranslation();
  const { checkedDomains } = useDomainFilter();
  const [includeParameterized] = useErdParameterized(page);
  return (
    <FavoriteButton
      label={filter.trim() || t(PAGE_NAMES[page])}
      target={{
        kind: "diagram",
        objectId: page,
        read: () =>
          diagramState({
            filter,
            panel,
            showWithdrawn,
            includeParameterized,
            tickedDomains: [...checkedDomains],
          }),
      }}
      disabled={empty}
      data-testid="erd-favorite"
    />
  );
}
