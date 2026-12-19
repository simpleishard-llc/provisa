// Copyright (c) 2026 Kenneth Stott
// Canary: 5a8c2e71-4d93-4b0f-8e16-f2c7a9d3b540
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2389: the Library page's folders and repositories are drawn at 1280 and 1900 wide: their list
// above the documents, a folder's panel with its last scan and the files it did not read, and the add
// form's folder and repository fields, with nothing pushing the page wider than the window. The
// library's answers are stubbed: a scanned folder, a repository being scanned and a file of the folder.
// The stubs use pet-store, a domain of the e2e org: the Documents page (a Context page, REQ-2277)
// shows only the documents of the org's own non-system domains.

import { test, expect, type Page } from "./coverage";

test.describe.configure({ timeout: 180_000 });

const COLLECTION = {
  source_id: null,
  ref: null,
  token: null,
  glob: "**/*",
  exclude_dirs: [".git", "node_modules", "__pycache__", ".venv", "venv"],
  domains: ["pet-store"],
  last_commit: null,
  added_by: "ada",
  added_at: "2026-12-10T09:00:00Z",
  scan_error: null,
};
const FOLDER = {
  ...COLLECTION,
  id: 5,
  title: "docs/policies",
  source_kind: "folder",
  source_id: "docs",
  root: "policies/retail/2026",
  scan_status: "ready",
  scanned_at: "2026-12-11T09:00:00Z",
  scan_report: {
    added: 12,
    changed: 3,
    unchanged: 140,
    retired: 2,
    skipped: [
      {
        path: "archive/scanned-agreement-with-a-very-long-file-name-from-2019.docx",
        reason:
          "'archive/scanned-agreement-with-a-very-long-file-name-from-2019.docx' could not be read",
      },
      {
        path: "copy-of-retention.md",
        reason: "its content is already in the library, as document 8",
      },
    ],
    to_read: 15,
    read: 15,
  },
  documents: 155,
};
const REPOSITORY = {
  ...COLLECTION,
  id: 6,
  title: "acme/compliance-policies",
  source_kind: "github",
  root: "https://github.com/acme/compliance-policies",
  ref: "main",
  token: "${secret:GITHUB_TOKEN}",
  glob: "docs/**/*.md",
  last_commit: "4f2a9c1e7b3d5f60a8c2e4b6d8f0a1c3e5b7d9f1",
  scan_status: "scanning",
  scanned_at: null,
  scan_report: {
    added: 4,
    changed: 0,
    unchanged: 0,
    retired: 0,
    skipped: [],
    to_read: 30,
    read: 4,
  },
  documents: 4,
};
const MEMBER = {
  id: 8,
  title: "Retention",
  source_kind: "folder",
  source: "/data/docs/policies/retail/2026/retention.md",
  media_type: "text/markdown",
  status: "kept",
  index_status: "ready",
  index_error: null,
  index_step: null,
  index_done: null,
  index_total: null,
  terms_note: null,
  domains: ["pet-store"],
  passages: 3,
  added_by: "ada",
  added_at: "2026-12-10T09:00:00Z",
  refreshed_at: null,
  replaced_at: null,
  collection_id: 5,
  member_path: "retention.md",
};

async function stubLibrary(page: Page): Promise<void> {
  const json = (body: unknown) => ({
    status: 200,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
  await page.route("**/admin/reference-library/**", async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname.replace(/^.*\/admin\/reference-library/, "");
    if (path === "/writable-domains")
      return route.fulfill(json({ domains: ["pet-store"], whole_org: true }));
    if (path === "/reviews-due") return route.fulfill(json({ documents: [] }));
    if (path === "/documents") return route.fulfill(json({ documents: [MEMBER] }));
    if (path === "/collections")
      return route.fulfill(
        json({
          collections: [REPOSITORY, FOLDER],
          defaults: { glob: "**/*", exclude_dirs: COLLECTION.exclude_dirs },
        }),
      );
    return route.fallback();
  });
}

async function noWiderThanTheWindow(page: Page): Promise<void> {
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow, "page wider than the window").toBeLessThanOrEqual(0);
}

for (const width of [1280, 1900]) {
  test(`lists the folders and repositories and opens a folder's panel at ${width}px`, async ({
    page,
  }, testInfo) => {
    await stubLibrary(page);
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/context/documents");
    const folder = page.getByTestId("reflib-collection-5");
    await expect(folder).toContainText("docs/policies", { timeout: 90_000 });
    await expect(page.getByTestId("reflib-scan-6")).toContainText("Reading 4 of 30");
    await expect(page.getByTestId("reflib-row-8")).toBeVisible();
    await folder.click();
    await expect(page.getByTestId("reflib-collection-report")).toContainText(
      "12 added, 3 re-indexed, 140 unchanged, 2 retired",
    );
    await expect(page.getByTestId("reflib-collection-skipped")).toContainText(
      "copy-of-retention.md",
    );
    // The list fits its card beside the panel, and no scan badge is cut.
    const fit = await page.evaluate(() => {
      const card = document.querySelector("[data-testid='reflib-collections']")!;
      const table = document.querySelector("[data-testid='reflib-collections-table']")!;
      const badges = [...document.querySelectorAll("[data-testid^='reflib-scan-']")];
      return {
        over: table.getBoundingClientRect().right - card.getBoundingClientRect().right,
        cut: badges.filter((b) => {
          const label = b.querySelector(".mantine-Badge-label") ?? b;
          return label.scrollWidth > label.clientWidth;
        }).length,
      };
    });
    expect(fit.over, "the folders list is wider than its card").toBeLessThanOrEqual(0.5);
    expect(fit.cut, "scan badges cut short").toBe(0);
    await testInfo.attach(`library-folder-panel-${width}.png`, {
      body: await page.screenshot(),
      contentType: "image/png",
    });
    await noWiderThanTheWindow(page);
  });

  test(`draws the add form's folder and repository fields at ${width}px`, async ({
    page,
  }, testInfo) => {
    await stubLibrary(page);
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/context/documents");
    await page.getByTestId("reflib-add").click({ timeout: 90_000 });
    await page.getByTestId("reflib-add-mode").getByText("Crawler", { exact: true }).click();
    await expect(page.getByTestId("reflib-add-uri")).toBeVisible();
    await expect(page.getByTestId("reflib-add-exclude")).toBeVisible();
    await testInfo.attach(`library-add-folder-${width}.png`, {
      body: await page.screenshot(),
      contentType: "image/png",
    });
    await noWiderThanTheWindow(page);
    await page.getByTestId("reflib-add-use-connection").check();
    await expect(page.getByTestId("reflib-add-source")).toBeVisible();
    await testInfo.attach(`library-add-folder-connection-${width}.png`, {
      body: await page.screenshot(),
      contentType: "image/png",
    });
    await noWiderThanTheWindow(page);
    await page
      .getByTestId("reflib-add-mode")
      .getByText("GitHub repository", { exact: true })
      .click();
    await expect(page.getByTestId("reflib-add-token")).toBeVisible();
    await testInfo.attach(`library-add-repository-${width}.png`, {
      body: await page.screenshot(),
      contentType: "image/png",
    });
    await noWiderThanTheWindow(page);
  });
}
