// Copyright (c) 2026 Kenneth Stott
// Canary: 59676b79-2b88-438c-a707-22a816c517df
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2187: what a click in the ERD opens for its reader. The panel it opens is on the Tables or the
// Relationships page, so the diagram offers a click only where that page opens to the reader and
// shows the item: a click never leads to nothing, or to a page that refuses them.

import { useMemo } from "react";
import { useAuth } from "../../context/AuthContext";
import {
  hasCapability,
  hidingDomains,
  meetsRequirement,
  TABLES_SURFACE,
} from "../../lib/capabilities";
import { pageRequirement } from "../../lib/entityHref";
import type { ListedTable } from "../../types/admin";

export interface ErdOpens {
  /** Whether the reader may open this table's panel. */
  table: (table: Pick<ListedTable, "domainId" | "viewSql">) => boolean;
  /** Whether the reader may open a relationship's panel: the Relationships page shows every one. */
  relationships: boolean;
  /** REQ-2459: whether the reader may open an entity's panel, on the Entities page. */
  entities: boolean;
}

/** `viewsPage`: the ERD is the Views page's, whose own panel opens a view. */
export function useErdOpens({ viewsPage = false }: { viewsPage?: boolean } = {}): ErdOpens {
  const { capabilities, selectedRoles } = useAuth();
  return useMemo(() => {
    const editor = hasCapability(capabilities, "table_registration");
    // REQ-1944: without table_registration the Tables page shows the domains a hiding right reaches.
    const governed =
      !editor && meetsRequirement(capabilities, TABLES_SURFACE)
        ? hidingDomains(selectedRoles)
        : new Set<string>();
    return {
      table: (table) =>
        editor ||
        governed === null ||
        governed.has(table.domainId) ||
        (viewsPage && Boolean(table.viewSql)),
      relationships: meetsRequirement(capabilities, pageRequirement("/relationships")),
      entities: meetsRequirement(capabilities, pageRequirement("/context/entities")),
    };
  }, [capabilities, selectedRoles, viewsPage]);
}
