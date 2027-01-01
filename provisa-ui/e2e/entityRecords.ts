// Copyright (c) 2026 Kenneth Stott
// Canary: 2c91e7d4-6a0b-4f58-9e37-b1d85c40fa26
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { Page } from "@playwright/test";

/** What an entity's panel opens on (REQ-2450): the Records tab, whose counts and search a spec with
 * an entity of its own answers for the entity `name`. */
export async function serveRecordsTab(
  page: Page,
  name: string,
  rows: { hub_key: string; display_name: string }[] = [],
) {
  await page.route(
    (url) => url.pathname === `/admin/entities/${name}/records`,
    (route) =>
      route.fulfill({ json: { built: true, records: 1204, source_rows: 3310, review: 2 } }),
  );
  await page.route(
    (url) => url.pathname === "/admin/entity-graph/rows",
    (route) => route.fulfill({ json: { rows, more: false } }),
  );
}
