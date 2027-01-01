// Copyright (c) 2026 SimpleIsHard LLC
// Canary: d960f13e-69ac-4ea1-9909-a5739292bd2f
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2375: Context Health's card of merges held for a steward, at 1280 and 1900: each held merge
// with why it is held and its two choices, whole inside the card, however long the names it holds.

import { test, expect } from "./coverage";
import { answerHealthReads, LONG_NAME } from "./healthCounts";
import type { HeldHubRow } from "../src/api/entities";

test.describe.configure({ timeout: 180_000 });

const email = (raw_value: string) => ({
  domain_id: "crm",
  key_space: "email_address",
  source_table: "customers",
  source_column: "email",
  raw_value,
});
const HELD: { held: HeldHubRow[]; hidden_count: number } = {
  held: [
    {
      entity: "party",
      hub_key: "k1",
      size: 1200,
      size_limit: 1000,
      domains: [
        { domain_id: "billing", name: "Acme Industries" },
        { domain_id: "crm", name: LONG_NAME },
      ],
      identifiers: [],
      decision: null,
      decided_by: null,
    },
    {
      entity: "party",
      hub_key: "k2",
      size: 7,
      size_limit: 1000,
      domains: [{ domain_id: "crm", name: "Ada Lee" }],
      identifiers: ["ada", "lee", "bob", "eve", "sam", "kim", "joe"].map((n) =>
        email(`${n}@example.com`),
      ),
      decision: "apart",
      decided_by: "ann",
    },
  ],
  hidden_count: 1,
};

for (const width of [1280, 1900]) {
  test(`held merges are drawn whole at ${width}px, and one is released`, async ({
    page,
  }, testInfo) => {
    await answerHealthReads(page);
    let served = HELD;
    await page.route(
      (url) => url.pathname === "/admin/entities/held",
      (route) => route.fulfill({ json: served }),
    );
    const decided: unknown[] = [];
    await page.route(
      (url) => url.pathname === "/admin/entities/party/held/k1",
      (route) => {
        decided.push(route.request().postDataJSON());
        served = { ...HELD, held: [{ ...HELD.held[0], decision: "release" }, HELD.held[1]] };
        return route.fulfill({ json: { entity: "party", hub_key: "k1", decision: "release" } });
      },
    );
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/context/health");
    const card = page.getByTestId("health-held");
    await expect(card.getByTestId("health-held-row-1")).toBeVisible({ timeout: 90_000 });
    await card.scrollIntoViewIfNeeded();
    await testInfo.attach(`held-merges-page-${width}.png`, {
      body: await page.screenshot({ fullPage: false }),
      contentType: "image/png",
    });
    // Nothing of the card is wider than it.
    const over = await card.evaluate((element) => {
      const edge = element.getBoundingClientRect().right;
      return [...element.querySelectorAll("*")]
        .filter((inner) => inner.getBoundingClientRect().right > edge + 1)
        .map((inner) => inner.textContent);
    });
    expect(over).toEqual([]);
    await card.getByTestId("health-held-release-0").click();
    await expect(card.getByTestId("health-held-decision-0")).toHaveText("Released");
    expect(decided).toEqual([{ decision: "release" }]);
    await testInfo.attach(`held-merges-card-${width}.png`, {
      body: await card.screenshot(),
      contentType: "image/png",
    });
  });
}
