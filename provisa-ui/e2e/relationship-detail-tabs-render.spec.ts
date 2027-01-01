// Copyright (c) 2026 Kenneth Stott
// Canary: 5298e0b1-a8aa-4fc8-bc0d-5b961a2e2349
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2366 (amended 2026-12-28): the relationship detail has four tabs, viewing and editing, drawn
// at 1280 and 1900 wide: a relationship through a junction, a foreign key with none, a function, a
// field Save would refuse on a tab not in view, and the panel expanded. The three relationships are
// the harness's own first one, answered with those ends; its tables are the harness's.

import type { Page, TestInfo } from "@playwright/test";
import { test, expect } from "./coverage";

test.describe.configure({ timeout: 240_000 });

type Rel = Record<string, unknown> & { targetTableId: number | null };

const PET_AGE = {
  name: "pet_age",
  sourceId: "pets",
  schemaName: "main",
  functionName: "pet_age",
  returns: "pets",
  arguments: [{ name: "pet_id", type: "integer" }],
  visibleTo: ["admin"],
  domainId: "pets",
  description: null,
  kind: "query",
};

/** The three relationships the page reads, each made of the harness's ``own``. */
function three(own: Rel) {
  const direct = {
    viaTableId: null,
    viaTableName: null,
    viaSourceColumn: null,
    viaTargetColumn: null,
    viaTypeColumn: null,
    viaTypeValue: null,
    viaLabelSource: null,
    shape: "direct",
    generated: false,
    withdrawn: false,
    codeResolver: null,
    sameEntity: false,
  };
  return [
    { ...own, ...direct, id: "tabs-fk", autoSuggested: true, cardinality: "many-to-one" },
    {
      ...own,
      ...direct,
      id: "tabs-junction",
      autoSuggested: false,
      viaTableId: own.targetTableId,
      viaTableName: own.targetTableName,
      viaSourceColumn: own.targetColumn,
      viaTargetColumn: "name",
      viaTypeColumn: "name",
      viaTypeValue: "bonded pair",
      viaLabelSource: "column",
      cypherType: "BONDED_PAIR",
      shape: "junction",
    },
    {
      ...own,
      ...direct,
      id: "tabs-function",
      autoSuggested: false,
      targetTableId: null,
      targetTableName: "",
      targetColumn: null,
      targetFunctionName: PET_AGE.name,
      functionArg: "pet_id",
      cardinality: "one-to-many",
    },
  ];
}

/** Both lists the page reads (its own, and the one that says which panel may open), and the
 *  function among the commands. */
async function answer(page: Page) {
  let found: (own: Rel) => void;
  const own = new Promise<Rel>((resolve) => (found = resolve));
  await page.route(
    (url) => url.pathname.endsWith("/admin/graphql"),
    async (route) => {
      const operation = route.request().postDataJSON()?.operationName;
      if (operation === "RelationshipsQuery") {
        const response = await route.fetch();
        const body = (await response.json()) as { data: { relationships: Rel[] } };
        const first = body.data.relationships.find((r) => r.targetTableId !== null && !r.generated);
        if (first === undefined) throw new Error("the harness holds no relationship to a table");
        found(first);
        return route.fulfill({ response, json: { data: { relationships: three(first) } } });
      }
      if (operation === "AllRelationshipsQuery")
        return route.fulfill({ json: { data: { allRelationships: three(await own) } } });
      return route.fallback();
    },
  );
  await page.route(
    (url) => url.pathname.endsWith("/admin/actions"),
    (route) => route.fulfill({ json: { functions: [PET_AGE], webhooks: [] } }),
  );
  await page.route(
    (url) => url.pathname.includes("/admin/entity-graph/relationships/tabs-"),
    (route) =>
      route.fulfill({
        json: { relation_kind: "identity", relation_kind_confirmed: false, edges: [] },
      }),
  );
  // REQ-1652: the foreign key's one side repeats values; a junction's ends have no one side.
  await page.route(
    (url) => /\/admin\/relationships\/tabs-[a-z]+\/repeats$/.test(url.pathname),
    (route) =>
      route.fulfill({
        json: {
          repeats: route.request().url().includes("tabs-fk") ? [{ end: "target", count: 12 }] : [],
          unread: 0,
        },
      }),
  );
}

const SECTIONS = ["overview", "join", "names", "meaning"] as const;

async function shot(page: Page, info: TestInfo, name: string) {
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect.soft(overflow, `${name}: the page is wider than the window`).toBeLessThanOrEqual(0);
  await page.screenshot({ path: info.outputPath(`${name}.png`) });
}

for (const width of [1280, 1900]) {
  test(`the relationship detail's four tabs at ${width}px`, async ({ page }, info) => {
    await answer(page);
    await page.setViewportSize({ width, height: 800 });
    const panel = page.getByTestId("relationships-split-panel");
    const tab = (section: string) => panel.getByTestId(`relationship-section-${section}`);
    const edit = async () => {
      await panel.getByRole("button", { name: "Edit" }).click();
      await expect(page.getByTestId("rel-edit-save")).toBeVisible();
    };

    for (const kind of ["fk", "junction", "function"]) {
      await page.goto(`/relationships?relationship=tabs-${kind}`);
      await expect(panel).toBeVisible({ timeout: 90_000 });
      for (const mode of ["view", "edit"]) {
        if (mode === "edit") await edit();
        await expect(panel.getByRole("tab")).toHaveCount(4);
        await expect
          .soft(panel.getByRole("tab"))
          .toHaveText([/^Overview/, /^Join/, /^Names/, /^Meaning/]);
        // What its one side repeats is said on every tab, viewing and editing.
        const repeats = panel.getByTestId("relationship-repeats");
        await expect(repeats).toHaveCount(kind === "fk" ? 1 : 0);
        for (const section of SECTIONS) {
          await tab(section).click();
          await expect(panel.getByTestId(`relationship-section-${section}-panel`)).toBeVisible();
          await shot(page, info, `${kind}-${mode}-${section}-${width}`);
        }
      }
    }

    // The tab is in the address and survives a reload.
    await page.goto("/relationships?relationship=tabs-fk&section=join");
    await expect(tab("join")).toHaveAttribute("aria-selected", "true", { timeout: 90_000 });
    await expect(panel.getByTestId("relationship-read-direct")).toBeVisible();

    // A many-to-one marked same entity, then another tab in view: Meaning says one to fix.
    await tab("meaning").click();
    await edit();
    await panel.getByTestId("relationship-same-entity").check();
    await shot(page, info, `refused-in-view-${width}`);
    await tab("names").click();
    await expect(panel.getByTestId("relationship-section-meaning-errors")).toHaveText("1");
    await shot(page, info, `refused-not-in-view-${width}`);

    // Expanded: the four sections together, each under its heading, with no tabs.
    for (const kind of ["junction", "fk"]) {
      await page.goto(`/relationships?relationship=tabs-${kind}`);
      await expect(panel).toBeVisible({ timeout: 90_000 });
      if (kind === "fk") await edit();
      await page.getByTestId("relationships-split-expand").click();
      await expect(panel.getByRole("tab")).toHaveCount(0);
      for (const section of SECTIONS) {
        const part = panel.getByTestId(`relationship-section-${section}-panel`);
        await part.scrollIntoViewIfNeeded();
        await expect(part).toBeVisible();
        await shot(page, info, `expanded-${kind}-${section}-${width}`);
      }
    }
    await page.unrouteAll({ behavior: "wait" });
  });
}
