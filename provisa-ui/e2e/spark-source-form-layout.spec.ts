// Copyright (c) 2026 SimpleIsHard LLC
// Canary: ba2edca2-bcc5-4455-9e78-09a9e09674a2
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2272: a Spark source's form, added and edited, laid out at 1280 and 1900 wide: its cluster's
// fields sit inside the panel, the boxes of a row share a line, and no empty row is left where a
// section's fields are not in view.

import { test, expect } from "./coverage";
import type { Page } from "@playwright/test";
import { clickHeadAction } from "./source-to-query-helpers";

test.describe.configure({ timeout: 240_000 });

const SHOTS = process.env.PROVISA_RENDER_DIR;
const CLUSTER = "spark-source-cluster";
const SOURCE = "spark_lake";
const SAVED =
  "sc://spark.example.com:15002/;use_ssl=true;user_id=ada;cluster_id=0923-164208-abc" +
  ";token=${secret:spark_token}";

/** What is out of place in the form: a field past the panel's edge, two boxes of one row not level,
 *  or a group with nothing in it that still takes a row. */
async function misplaced(page: Page): Promise<string[]> {
  return page.evaluate(() => {
    const out: string[] = [];
    const root = document.documentElement;
    if (root.scrollWidth > root.clientWidth) out.push("the page is wider than the window");
    const form = document.querySelector("form.form-layout, .form-read");
    if (!form) return ["no form"];
    const edge = form.getBoundingClientRect();
    const boxes = [...form.querySelectorAll<HTMLElement>(".form-field")].filter(
      (f) => f.getClientRects().length > 0,
    );
    for (const box of boxes) {
      const at = box.getBoundingClientRect();
      if (at.right > edge.right + 1 || at.left < edge.left - 1)
        out.push(`outside the form: ${box.textContent}`);
    }
    for (const group of form.querySelectorAll<HTMLElement>(".form-field-group")) {
      const inputs = [
        ...group.querySelectorAll<HTMLElement>(
          ".mantine-Input-wrapper, .form-field--after-label > button",
        ),
      ].map((i) => i.getBoundingClientRect());
      for (const [i, one] of inputs.entries())
        for (const other of inputs.slice(i + 1)) {
          const sameRow = Math.abs(one.top - other.top) < 20;
          if (sameRow && Math.abs(one.top - other.top) > 2)
            out.push(`not level: ${group.textContent} ${one.top} ${other.top}`);
        }
    }
    for (const group of form.querySelectorAll<HTMLElement>(".form-field-group, .form-checks"))
      if (group.childElementCount === 0 && group.getClientRects().length > 0)
        out.push(`an empty ${group.className}`);
    return out;
  });
}

for (const width of [1280, 1900]) {
  test(`a Spark source is added and edited at ${width}px`, async ({ page }, testInfo) => {
    const seen: string[] = [];
    const shot = async (name: string) => {
      const file = `spark-${name}-${width}.png`;
      const body = await page.screenshot({
        animations: "disabled",
        ...(SHOTS ? { path: `${SHOTS}/${file}` } : {}),
      });
      await testInfo.attach(file, { body, contentType: "image/png" });
      seen.push(...(await misplaced(page)).map((m) => `${name}: ${m}`));
    };
    const field = (id: string) => page.getByTestId(`${CLUSTER}-${id}`);
    await page.setViewportSize({ width, height: 900 });
    // Registering a Spark source connects to its cluster, and none runs here: the source edited
    // below is a registered one of the instance, listed as a Spark source with the cluster added.
    await page.route("**/admin/graphql", async (route) => {
      const response = await route.fetch();
      const body = (await response.json()) as { data?: { sources?: { id: string }[] } };
      const base = body.data?.sources?.find((s) => s.id === "pet-store-sqlite");
      if (base)
        body.data!.sources!.push({
          ...base,
          ...{ type: "spark", path: null, host: "", database: "", mappingJson: null },
          ...{ id: SOURCE, federationHintsJson: JSON.stringify({ cluster: SAVED }) },
        });
      return route.fulfill({ response, json: body });
    });

    await page.goto("/sources?new=spark");
    await expect(field("host")).toBeVisible({ timeout: 90_000 });
    await expect(field("default")).toBeVisible();
    await shot("add-blank");

    await page.getByTestId("sources-id-input").fill("spark_new");
    await field("host").fill("sc://spark.example.com");
    await field("port").fill("99999");
    await field("credential").fill("not-a-reference");
    await shot("add-refused");

    await field("paste").click();
    await page
      .getByTestId(`${CLUSTER}-paste-input`)
      .fill(
        "sc://spark.example.com:15002/;use_ssl=true;user_id=ada;cluster_id=0923-164208-abc;token=dapi0",
      );
    await shot("add-paste");
    await page.getByTestId(`${CLUSTER}-paste-apply`).click();
    await expect(page.getByTestId(`${CLUSTER}-paste-secret`)).toBeVisible();
    await shot("add-paste-token");
    await page.getByTestId(`${CLUSTER}-paste-apply`).click();
    await expect(field("host")).toHaveValue("spark.example.com");
    await expect(field("credential")).toHaveValue("${secret:spark_spark_example_com_token}");
    await expect(field("extra")).toBeVisible();
    await shot("add-filled");
    // The note of the other parameters has a line of its own: the user starts the next one.
    const left = async (id: string) => (await field(id).boundingBox())!.x;
    expect(await left("user")).toBe(await left("host"));

    await page.goto(`/sources?expanded=${SOURCE}`);
    await expect(page.getByTestId("source-read")).toBeVisible({ timeout: 90_000 });
    await shot("read");
    await clickHeadAction(page.getByTestId("source-detail-edit"));
    await expect(page.getByTestId("sources-edit-submit")).toBeVisible();
    for (const section of ["overview", "authentication", "load", "governance"]) {
      const tab = page.getByTestId(`source-section-${section}`);
      await tab.click();
      await shot(`edit-${section}`);
    }
    expect(seen).toEqual([]);
  });
}
