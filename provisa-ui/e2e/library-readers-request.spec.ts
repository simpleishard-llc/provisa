// Copyright (c) 2026 Kenneth Stott
// Canary: 7c2e9a41-3b8d-4f60-a5e1-9d4b2c8f0e37
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2282: a person who lacks the table registration right in a domain asks the org admins for a
// document's new domain set from the library's Readers tab. The tab, its request button and the
// request dialog are drawn at 1280 and at 1900 wide, with nothing pushing the page wider than the
// window. The library's answers are stubbed: a document related to pet-store, and a caller whose
// right reaches pet-store alone. The stubs use pet-store, a domain of the e2e org: the Documents page
// (a Context page, REQ-2277) shows only the documents of the org's own non-system domains.

import { test, expect, type Page } from "./coverage";

test.describe.configure({ timeout: 180_000 });

const DOC = {
  id: 3,
  title: "Client onboarding policy",
  source_kind: "url",
  source: "https://policies.example.com/client.html",
  media_type: "text/html",
  status: "kept",
  index_status: "ready",
  index_error: null,
  index_step: null,
  index_done: null,
  index_total: null,
  terms_note: null,
  domains: ["pet-store"],
  passages: 1,
  added_by: "ada",
  added_at: "2026-10-20T09:12:00Z",
  refreshed_at: null,
  replaced_at: null,
};

async function stubLibrary(page: Page): Promise<string[][]> {
  const requested: string[][] = [];
  const json = (body: unknown) => ({
    status: 200,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
  await page.route("**/admin/reference-library/**", async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname.replace(/^.*\/admin\/reference-library/, "");
    if (path === "/writable-domains")
      return route.fulfill(json({ domains: ["pet-store"], whole_org: false }));
    if (path === "/reviews-due") return route.fulfill(json({ documents: [] }));
    if (path === "/documents") return route.fulfill(json({ documents: [DOC] }));
    // REQ-2389: no folder or repository here.
    if (path === "/collections")
      return route.fulfill(json({ collections: [], defaults: { glob: "**/*", exclude_dirs: [] } }));
    if (path === "/documents/3")
      return route.fulfill(
        json({
          ...DOC,
          passage_list: [
            {
              ordinal: 0,
              section: "Who is a Client",
              page: null,
              text: "A Client holds an account.",
            },
          ],
        }),
      );
    if (path === "/documents/3/cited-by")
      return route.fulfill(json({ terms: [], drifted: 0, tags: [], tag_assignments: [] }));
    if (path === "/documents/3/terms")
      return route.fulfill(
        json({
          state: "done",
          reason: null,
          step: null,
          batch: null,
          batches: null,
          scan_id: null,
          found: 0,
          waiting: 0,
          terms: [],
        }),
      );
    if (path === "/documents/3/domain-request") {
      requested.push(route.request().postDataJSON().domains);
      return route.fulfill(json({ id: 41, status: "pending" }));
    }
    return route.fallback();
  });
  return requested;
}

async function overflow(page: Page): Promise<number> {
  return page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
}

for (const width of [1280, 1900]) {
  test(`the Readers tab raises a domains request at ${width}px`, async ({ page }, testInfo) => {
    await page.setViewportSize({ width, height: 900 });
    const requested = await stubLibrary(page);
    await page.goto("/context/documents");
    await page.getByTestId("reflib-row-3").click({ timeout: 90_000 });
    await page.getByTestId("reflib-tab-readers").click();
    const button = page.getByTestId("reflib-request-domains");
    await expect(button).toBeVisible();
    await expect(button).toHaveText("Request a change of readers");
    expect(await overflow(page), "the tab: page wider than the window").toBeLessThanOrEqual(0);
    await testInfo.attach(`readers-tab-${width}.png`, {
      body: await page.screenshot({ fullPage: false }),
      contentType: "image/png",
    });

    await button.click();
    const dialog = page.getByRole("dialog");
    await expect(dialog).toContainText("Request a change of readers");
    await dialog.getByTestId("reflib-request-domains-select").click();
    await page.getByRole("option", { name: "Whole organization" }).click();
    await dialog.locator(".mantine-Modal-title").click();
    await expect(dialog).toBeVisible();
    await testInfo.attach(`readers-request-dialog-${width}.png`, {
      body: await page.screenshot({ fullPage: false }),
      contentType: "image/png",
    });
    expect(await overflow(page), "the dialog: page wider than the window").toBeLessThanOrEqual(0);
    await dialog.getByTestId("reflib-request-send").click();

    await expect(page.getByTestId("reflib-request-sent")).toContainText(
      "Request 41 sent to the org admins.",
    );
    expect(requested).toEqual([["*"]]);
    await testInfo.attach(`readers-request-sent-${width}.png`, {
      body: await page.screenshot({ fullPage: false }),
      contentType: "image/png",
    });
  });
}
