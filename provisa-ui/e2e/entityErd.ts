// Copyright (c) 2026 Kenneth Stott
// Canary: ceca3620-0b18-4f63-a218-d32cc80b819e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2459: what GET /admin/entities/tables answers for the ERD's Entities view, over whatever tables
// the backend holds: each entity named is one of them, so its box is drawn. One of them the ERD draws
// as it opens: of no system domain, which the domain filter leaves unticked until it is chosen, and not
// parameterized, which the ERD leaves out until they are included.

import type { Page } from "@playwright/test";
import { isAssignableDomain } from "../src/lib/internalDomains";

interface ServedTable {
  id: number;
  domainId: string;
  columns: { nativeFilterType?: string | null }[];
}

/** The tables of an answer holding what says whether the ERD draws them; none for any other. */
const drawable = (tables: Partial<ServedTable>[]) =>
  tables
    .filter(
      (t): t is ServedTable =>
        t.id !== undefined && t.domainId !== undefined && t.columns !== undefined,
    )
    .filter((t) => isAssignableDomain(t.domainId))
    .filter((t) => t.columns.every((c) => c.nativeFilterType === null))
    .map((t) => t.id);

export async function serveEntityTables(page: Page, names: string[]) {
  let read: (ids: number[]) => void;
  const ids = new Promise<number[]>((resolve) => {
    read = resolve;
  });
  page.on("response", async (response) => {
    if (!new URL(response.url()).pathname.endsWith("/graphql")) return;
    const body = (await response.json().catch(() => null)) as {
      data?: { tables?: Partial<ServedTable>[] };
    } | null;
    const held = drawable(body?.data?.tables ?? []);
    if (held.length >= names.length) read(held);
  });
  await page.route(
    (url) => url.pathname === "/admin/entities/tables",
    async (route) => {
      const held = await ids;
      await route.fulfill({
        json: {
          views: [],
          entities: names.map((name, i) => ({
            name,
            definition: null,
            hub_table_id: null,
            tables: [held[i]],
            references: [],
          })),
        },
      });
    },
  );
}
