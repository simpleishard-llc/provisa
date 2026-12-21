// Copyright (c) 2026 Kenneth Stott
// Canary: 5e1b7c93-4a2d-4f86-b0c3-8d9e2f61a7b4
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2259, REQ-2260 (maintainer 2026-12-21): a Context Health count links to the Ontology page's
// term list under the filters it counts. That link decides the visit: the term left open on the
// page before is not reopened, and the address names no term.

import { test, expect } from "./coverage";

// The identity bootstrap (app boot, /setup/status, /auth/me, roles) precedes the list.
test.describe.configure({ timeout: 120_000 });

test("the Visible to agents count opens the term list with no term, at 1280px", async ({
  page,
  request,
}) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  const read = await request.get("/admin/glossary/terms?include_deprecated=true");
  if (!read.ok()) throw new Error(`listing terms: ${read.status()} ${await read.text()}`);
  const terms = (await read.json()) as { id: number; agent_visible: boolean }[];
  // The maintainer's case: the term left open is one the agents filter leaves out.
  const left = terms.find((t) => !t.agent_visible);
  if (!left) throw new Error("no glossary term hidden from agents");
  if (!terms.some((t) => t.agent_visible)) throw new Error("no glossary term visible to agents");

  // The term is opened on the Ontology page, so the page remembers it (REQ-2260).
  await page.goto(`/context/ontology?term=${left.id}`);
  await expect(page.getByTestId("glossary-list")).toBeVisible({ timeout: 60_000 });
  await expect(page).toHaveURL(new RegExp(`[?&]term=${left.id}(&|$)`));

  await page.goto("/context/health");
  const count = page.getByTestId("health-terms-agent-visible");
  await expect(count).toBeVisible({ timeout: 60_000 });
  await count.click();

  // ?panel=terms is read once and dropped; the filter stays, and no term is added.
  await expect(page).toHaveURL(/\/context\/ontology\?agentVisible=1$/);
  await expect(page.getByTestId("glossary-list")).toBeVisible({ timeout: 60_000 });
  await expect(page.getByTestId("glossary-agent-visible-only")).toBeChecked();
  // The list's read answered: every row it shows is drawn, and none of them is open.
  await expect(page.locator('[data-testid^="glossary-item-"]').first()).toBeVisible({
    timeout: 60_000,
  });
  expect(new URL(page.url()).searchParams.has("term")).toBe(false);
  await expect(page.getByTestId("detail-out-of-list")).toHaveCount(0);
});
