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
// the backend holds: each entity named is one of them, so its box is drawn.

import type { Page } from "@playwright/test";

export async function serveEntityTables(page: Page, names: string[]) {
  let read: (ids: number[]) => void;
  const ids = new Promise<number[]>((resolve) => {
    read = resolve;
  });
  page.on("response", async (response) => {
    if (!new URL(response.url()).pathname.endsWith("/graphql")) return;
    const body = (await response.json().catch(() => null)) as {
      data?: { tables?: { id?: number }[] };
    } | null;
    const held = (body?.data?.tables ?? []).flatMap((t) => (t.id === undefined ? [] : [t.id]));
    if (held.length > names.length) read(held);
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
