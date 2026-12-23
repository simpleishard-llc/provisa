// Copyright (c) 2026 Kenneth Stott
// Canary: 1d7f4a92-6e38-4b05-9c21-a8e3f5b7d064
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { test, expect, type Page } from "./coverage";
import type { Locator } from "@playwright/test";
import { withBody } from "./response-body";

/**
 * REQ-2127, REQ-2128: a data product's detail panel and its graph, against the real backend and
 * its real meta views (data_products_meta and its relationships, data_product_edges,
 * checked_table_id). Nothing is stubbed: the e2e config registers the pet store's "Pet Health"
 * product, whose members are pets and vets, whose command is add_pet and whose checkers
 * pets_quality and vets_quality scan pets and vets.
 *
 * The panel's core is read from the meta domain as the user: the GraphQL query it runs, replayed as
 * the same role, answers what the panel was answered.
 */

const PRODUCT = "pet_health";

interface GraphQLAnswer {
  data: unknown;
  errors?: unknown;
  extensions: Record<string, unknown>;
}

/** A /data/graphql answer without `extensions.timings`: how long each run took (REQ-2441), which
 * differs between two runs of one query. Everything else in the answer is kept. */
function lessTimings(answer: GraphQLAnswer) {
  const { timings, ...extensions } = answer.extensions;
  expect(timings, "every answer carries its timings").toBeDefined();
  return { ...answer, extensions };
}

/** Every /data and /admin answer refused (status >= 400), whole: what a failure names. */
function recordRefusals(page: Page): string[] {
  const refused: string[] = [];
  page.on("response", async (r) => {
    const path = new URL(r.url()).pathname;
    if (r.status() < 400 || !/^\/(data|admin)\//.test(path)) return;
    const req = r.request();
    let body: string;
    try {
      body = await r.text();
    } catch (e) {
      body = `(body unreadable: ${String(e)})`;
    }
    refused.push(
      `${r.status()} ${req.method()} ${path} role=${req.headers()["x-provisa-role"] ?? "-"}` +
        `\n  sent: ${(req.postData() ?? "").slice(0, 600)}\n  answered: ${body.slice(0, 1200)}`,
    );
  });
  return refused;
}

/** ``locator`` comes into view, or the failure names every refused request on the way. */
async function shows(locator: Locator, refused: string[], timeout: number) {
  try {
    await expect(locator).toBeVisible({ timeout });
  } catch (e) {
    throw new Error(
      `${e instanceof Error ? e.message : String(e)}\n\nRefused requests (${refused.length}):\n` +
        (refused.join("\n") || "(none)"),
      { cause: e },
    );
  }
}

/** Opens the panel's `section` row: every row but Offers starts closed, and a closed row's content
 * is not mounted (Related, its commands and graph, always; every row under reduced motion).
 * Details, the product's own fields, is the header's row. */
async function openSection(page: Page, section: string) {
  const toggle = page.getByTestId(
    section === "details"
      ? `data-product-card-details-${PRODUCT}-toggle`
      : `data-product-row-${section}-${PRODUCT}-toggle`,
  );
  await toggle.click();
  await expect(toggle).toHaveAttribute("aria-expanded", "true");
}

test.describe("a data product's panel and graph, read from the meta domain", () => {
  // The first navigation compiles the page's chunks and the panel's reads run after the list's.
  test.setTimeout(180_000);

  test("the panel's core is the meta domain's answer, and its GraphQL query replayed answers the same", async ({
    page,
  }) => {
    const panelRead = page.waitForRequest(
      (r) => r.url().endsWith("/data/graphql") && (r.postData() ?? "").includes("DataProductPanel"),
    );
    const panelAnswer = withBody(
      page.waitForResponse(
        (r) =>
          r.url().endsWith("/data/graphql") &&
          (r.request().postData() ?? "").includes("DataProductPanel"),
      ),
    );
    const refused = recordRefusals(page);
    await page.goto(`/data-products?product=${PRODUCT}`);
    await shows(page.getByTestId(`data-product-detail-${PRODUCT}`), refused, 90_000);

    // The product's own fields (the SQL read of its row), in the Details row, which starts closed.
    await openSection(page, "details");
    await expect(page.getByTestId(`data-product-read-${PRODUCT}`)).toContainText("Pet Health", {
      timeout: 60_000,
    });
    // Its members and its checkers with the table each scans (the nested read), in Quality.
    await openSection(page, "quality");
    const ports = page.getByTestId(`data-product-detail-tables-${PRODUCT}`);
    await expect(ports).toContainText("pet-store.pets");
    await expect(ports).toContainText("pet-store.vets");
    await expect(ports).not.toContainText("pets_quality");
    const dq = page.getByTestId(`data-product-detail-dq-tables-${PRODUCT}`);
    await expect(dq).toContainText("pets_quality");
    await expect(dq).toContainText("scans pet-store.pets");
    // Its command, in Related.
    await openSection(page, "related");
    await expect(page.getByTestId(`data-product-detail-commands-${PRODUCT}`)).toContainText(
      "add_pet",
    );

    // The GraphQL the panel ran, replayed as the same role, answers the same.
    const sent = await panelRead;
    const shown: string = JSON.parse(sent.postData() ?? "{}").query;
    const answered = (await panelAnswer).json<GraphQLAnswer>();
    const replay = await page.request.post("/data/graphql", {
      headers: {
        "Content-Type": "application/json",
        "X-Provisa-Role": (await sent.headerValue("x-provisa-role")) ?? "",
      },
      data: { query: shown, variables: {} },
    });
    expect(replay.ok()).toBe(true);
    expect(lessTimings((await replay.json()) as GraphQLAnswer)).toEqual(lessTimings(answered));
  });

  test("the panel's graph loads in view, and expands to the product's own graph", async ({
    page,
  }) => {
    const refused = recordRefusals(page);
    await page.goto(`/data-products?product=${PRODUCT}`);
    await shows(page.getByTestId(`data-product-detail-${PRODUCT}`), refused, 90_000);
    await openSection(page, "related");
    const kg = page.getByTestId("graph-panel");
    await kg.scrollIntoViewIfNeeded();
    // data-ready: three.js has loaded and the scene is drawn.
    await shows(page.locator('[data-testid="graph-panel-stage"][data-ready]'), refused, 60_000);
    // REQ-2174: the card is the ontology focused on the product: its legend names what it draws
    // (the product and its tables), its depth is chosen in place, and the explorer's other
    // controls are only in its expanded view.
    const legend = page.getByTestId("graph-panel-stage").locator(".p3d-legend");
    await expect(legend).toContainText("data product");
    await expect(legend).toContainText("table");
    await expect(page.getByTestId("graph-panel-depth")).toBeVisible();
    // REQ-2174 (amended 2026-11-07): its hops are named by the product they count from, and it
    // opens at 1 hop with Related tables on.
    await expect(page.getByTestId("graph-panel-depth-label")).toHaveText("Hops from Pet Health");
    await expect(
      page.getByTestId("graph-panel-depth").getByRole("radio", { name: "1" }),
    ).toBeChecked();
    await expect(page.getByTestId("graph-panel-related")).toBeChecked();
    await expect(page.getByTestId("graph-panel-layers-menu")).toHaveCount(0);

    await page.getByTestId("graph-panel-expand").click();
    await shows(page.locator('[data-testid="graph3d-stage"][data-ready]'), refused, 60_000);
    // REQ-2174 (amended 2026-11-09, A PRODUCT OPENS ON ITSELF): the product alone -- its tables,
    // their columns and the terms grounded on them -- selected, with the rest of the model on
    // asking. (Amended 2026-11-12, A HOP IS A STEP BETWEEN TERMS:) that grounding comes with the
    // product at any hop count, so the expanded graph opens at 1 hop.
    await expect(page.getByTestId("graph3d-detail")).toContainText("Pet Health");
    await expect(page.getByTestId("graph3d-depth-label")).toHaveText("Hops from Pet Health");
    await expect(
      page.getByTestId("graph3d-depth").getByRole("radio", { name: "1" }),
    ).toBeChecked();
    await expect(page.getByTestId("graph3d-rest")).not.toBeChecked();
  });

  test("the Product map draws every product", async ({ page }) => {
    const refused = recordRefusals(page);
    await page.goto("/data-products");
    await page.getByTestId("product-map-open").click({ timeout: 90_000 });
    await shows(page.locator('[data-testid="graph3d-stage"][data-ready]'), refused, 60_000);
    // REQ-2174: the whole ontology, its products drawn.
    await expect(page.getByRole("radio", { name: "Ontology" })).toBeChecked();
    // Both of the config's products, and their domains, are in the map's counts.
    const shown = page.getByTestId("graph3d").locator(".p3d-detail");
    await expect(shown).toContainText("data product");
    await expect(shown.locator(".p3d-row", { hasText: "data product" })).toContainText("2");
  });
});
