// Copyright (c) 2026 Kenneth Stott
// Canary: 2c9f7a41-d8b3-4e65-91a0-f63e5b2d8c17
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2259: Context Health against the real backend -- the steward summary and every card read
// from the server; a draft made here is counted among the drafts in review, and the count links
// to the Ontology page's drafts. The term is made under a name unique to the attempt and deleted
// after.

import { test, expect } from "./coverage";

test("Context Health shows the steward summary and a card per signal, read from the server", async ({
  page,
  request,
}, testInfo) => {
  const before = await request.get("/admin/glossary/terms?include_deprecated=false");
  if (!before.ok()) throw new Error(`listing terms: ${before.status()} ${await before.text()}`);
  const terms = (await before.json()) as { name: string; status: string; domains: string[] }[];
  // A term needs at least one domain; the draft sits in the seeded "species" term's domains.
  const species = terms.find((t) => t.name === "species");
  if (!species) throw new Error('no glossary term "species"');
  const tag = `ch${Date.now().toString(36)}${testInfo.retry}`;
  let id: number | null = null;
  // The Terms card counts the terms of the domains in view (REQ-2259), never a system domain's
  // (REQ-2277, amended 2026-12-16): the e2e org lists the Entities system domain, so the card's
  // read names the domains it counts. Its count is checked once that read has answered.
  const narrowedRead = () =>
    page.waitForResponse(
      (r) => {
        const url = new URL(r.url());
        return (
          url.pathname === "/admin/glossary/terms" &&
          url.searchParams.get("include_deprecated") === "true" &&
          url.searchParams.getAll("domains").length > 0
        );
      },
      { timeout: 60_000 },
    );
  const draftsIn = async (read: Promise<import("@playwright/test").Response>) => {
    const answered = await read;
    expect(answered.ok(), `the card's terms read: ${answered.status()}`).toBe(true);
    return ((await answered.json()) as { status: string }[]).filter((t) => t.status === "draft")
      .length;
  };
  try {
    await page.goto("/");
    const firstRead = narrowedRead();
    await page.getByTestId("nav-group-context").click();
    await page
      .locator(".section-nav")
      .getByRole("link", { name: "Context Health", exact: true })
      .click();
    await expect(page).toHaveURL(/\/context\/health$/);

    await expect(page.getByTestId("glossary-stewardship")).toBeVisible({ timeout: 60_000 });
    for (const card of ["terms", "drift", "tags-lost", "classification", "documents", "sync"]) {
      await expect(page.getByTestId(`health-${card}`)).toBeVisible();
      await expect(page.getByTestId(`health-${card}-error`)).toHaveCount(0);
    }
    const draftCount = page.getByTestId("health-terms-drafts");
    const drafts = await draftsIn(firstRead);
    await expect(draftCount).toHaveText(String(drafts));
    const made = await request.post("/admin/glossary/terms", {
      data: {
        name: `${tag} draft`,
        definition: "Waiting for a steward.",
        domains: species.domains,
      },
    });
    if (!made.ok()) throw new Error(`creating a draft: ${made.status()} ${await made.text()}`);
    id = ((await made.json()) as { id: number }).id;
    const secondRead = narrowedRead();
    await page.reload();
    expect(await draftsIn(secondRead)).toBe(drafts + 1);
    await expect(draftCount).toHaveText(String(drafts + 1));
    // REQ-2259: the count opens the Ontology page's term list filtered to the drafts it counts;
    // the page reads ?panel=terms once and drops it, keeping the filter (useGlossaryPanel.ts).
    await draftCount.click();
    await expect(page).toHaveURL(/\/context\/ontology\?status=draft$/);
  } finally {
    // A delete retires the term (REQ-2248); the page leaves for the Glossary, which reads its
    // entries once and asks nothing per term, before the term goes.
    await page.goto("/context/glossary");
    await expect(page.getByTestId("glossary-page")).toBeVisible({ timeout: 60_000 });
    if (id !== null) expect((await request.delete(`/admin/glossary/terms/${id}`)).ok()).toBe(true);
  }
});

// REQ-2281 rules 7 and 8: the suspicious relationships card reads the consistency counts from the
// server (uncovered table relationships per pair of terms, rolled up; unstated term edges; term
// edges between entities with no entity edges; what waits on approval; keyed entities) and lays
// out at 1280 and 1900 wide with nothing pushing the page wider than the window.
for (const width of [1280, 1900]) {
  test(`Context Health shows the relationship consistency counts at ${width}px`, async ({
    page,
    request,
  }, testInfo) => {
    // The budget holds the page's consistency read (up to 120 s) besides the test's own.
    test.setTimeout(180_000);
    const read = await request.get("/admin/relationships/consistency");
    if (!read.ok()) throw new Error(`consistency: ${read.status()} ${await read.text()}`);
    const counts = (await read.json()) as { uncovered: { count: number }; keyed: string[] };
    await page.setViewportSize({ width, height: 900 });
    // The card's frame shows before its read answers, and the page asks every card's read at once:
    // on a busy backend the consistency read answers well after the frame. The counts are
    // checked once the page's own read has answered.
    const pageRead = page.waitForResponse(
      (r) => new URL(r.url()).pathname === "/admin/relationships/consistency",
      { timeout: 120_000 },
    );
    await page.goto("/context/health");
    const card = page.getByTestId("health-relationships");
    await expect(card).toBeVisible({ timeout: 60_000 });
    const answered = await pageRead;
    expect(answered.ok(), `the page's consistency read: ${answered.status()}`).toBe(true);
    await expect(page.getByTestId("health-relationships-error")).toHaveCount(0);
    await expect(page.getByTestId("health-consistency")).toBeVisible();
    await expect(page.getByTestId("health-consistency-uncovered-total")).toHaveText(
      String(counts.uncovered.count),
    );
    await expect(page.getByTestId("health-consistency-keyed-total")).toHaveText(
      String(counts.keyed.length),
    );
    await card.scrollIntoViewIfNeeded();
    const shot = testInfo.outputPath(`context-health-consistency-${width}.png`);
    await card.screenshot({ path: shot });
    await testInfo.attach(`context-health-consistency-${width}.png`, {
      path: shot,
      contentType: "image/png",
    });
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow, "page wider than the window").toBeLessThanOrEqual(0);
  });
}
