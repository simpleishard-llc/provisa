// Copyright (c) 2026 Kenneth Stott
// Canary: 126da730-3049-42ea-9e28-600039a2febf
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useMemo } from "react";
import { useDomainFilter } from "../../context/DomainFilterContext";
import { useBringDomains } from "../../hooks/useQueryDomains";
import { domainInPath, type NamedObject } from "../../lib/queryNames/names";
import { modelTableName } from "../../naming";
import type { ListedTable, Relationship } from "../../types/admin";
import { parseHandedUrl } from "./handedUrl";

/** The related tables a URL's ?include= reaches from ``from``: each path is relationship names, a
 * column's perhaps last. */
function includedTables(
  include: readonly string[],
  from: ListedTable,
  tables: readonly ListedTable[],
  relationships: readonly Relationship[],
): NamedObject[] {
  return include.flatMap((path) => {
    const reached: NamedObject[] = [];
    let at = from.id;
    for (const step of path.split(".")) {
      const rel = relationships.find((r) => r.sourceTableId === at && r.physicalName === step);
      const target = tables.find((tb) => tb.id === rel?.targetTableId);
      if (target === undefined) break;
      reached.push({ text: step, from: 0, to: 0, domains: [target.domainId] });
      at = target.id;
    }
    return reached;
  });
}

/** REQ-2376 (amended 2026-12-23): a handed URL brings in the domain in its path and those of the
 * tables it includes. ``modelRead`` is false while the tables or relationships are being read. */
export function useHandedUrlDomains(
  nav: { url: string; seq: number } | null,
  tables: readonly ListedTable[],
  relationships: readonly Relationship[],
  modelRead: boolean,
): void {
  const { domains } = useDomainFilter();
  const handed = useMemo(() => {
    if (nav === null) return null;
    const url = parseHandedUrl(nav.url, []);
    if (url === null) return { seq: nav.seq, names: [] };
    const inPath = domainInPath(url.domainId, domains);
    if (url.include.length === 0) return { seq: nav.seq, names: inPath };
    if (!modelRead) return { seq: nav.seq, names: null };
    const table = tables.find(
      (tb) => tb.domainId === url.domainId && modelTableName(tb) === url.tableName,
    );
    const included = table ? includedTables(url.include, table, tables, relationships) : [];
    return { seq: nav.seq, names: [...inPath, ...included] };
  }, [nav, domains, tables, relationships, modelRead]);
  useBringDomains(handed);
}
