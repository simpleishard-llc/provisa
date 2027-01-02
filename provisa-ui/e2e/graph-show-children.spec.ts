// Copyright (c) 2026 Kenneth Stott
// Canary: 63e5d533-be7c-48f0-b5bc-0a6ecc1bb20b
// Canary: placeholder
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.

import { test, expect, BACKEND_URL } from "./coverage";
import { scopedStorageKey } from "./storageScope";

type CyBox = { x1: number; y1: number; x2: number; y2: number };
type CyBoxOptions = { includeLabels: boolean; includeOverlays: boolean };
type CyNode = {
  id: () => string;
  length: number;
  renderedBoundingBox: (options: CyBoxOptions) => CyBox;
};
type CyInstance = {
  nodes: () => CyNode[];
  $id: (id: string) => {
    renderedPosition: () => { x: number; y: number };
    renderedBoundingBox: (options: CyBoxOptions) => CyBox;
    length: number;
  };
};

async function getOverlayKeys(page: import("@playwright/test").Page): Promise<string[]> {
  return page.evaluate(() => {
    const od = (window as unknown as Record<string, unknown>).__overlayData as
      Map<string, unknown> | undefined;
    return od ? Array.from(od.keys()) : [];
  });
}

test("show children for two nodes keeps both visible", async ({ page }) => {
  // The test exercises the "Show children" context-menu action which fetches Pets data via
  // HAS_PETS relationships.  DuckDB materialises Inquiries and Pets independently; global-setup
  // warms both, but belt-and-suspenders: pre-warm here too so any post-setup server restart
  // doesn't cause a cold-start during the test.
  // Timeout breakdown: pre-warm (fast if warm, 90s if cold) + page interactions ~40s ⇒ 180s.
  // The sharepoint/splunk specs that used to stall this backend with a ~135s Trino catalog init
  // now run in their own lane (playwright.config.ts TRINO_SPECS), so that budget is gone.
  test.setTimeout(180000);
  // Every step below carries its OWN timeout. Playwright's actionTimeout and navigationTimeout
  // both default to 0 (unbounded), so an unqualified post/goto/reload hangs until the test wall
  // and the report then blames whatever line the clock happened to expire on rather than the
  // step that actually stalled.
  const PREWARM_MS = 60000;
  await page.request.post(`${BACKEND_URL}/data/cypher`, {
    data: { query: "MATCH (n:PetStore:Inquiries) RETURN n LIMIT 5", variables: {} },
    timeout: PREWARM_MS,
  });
  await page.request.post(`${BACKEND_URL}/data/cypher`, {
    data: { query: "MATCH (n:PetStore:Pets) RETURN n LIMIT 5", variables: {} },
    timeout: PREWARM_MS,
  });
  // Set pending query before navigation so the page auto-runs it on mount
  await page.goto("/graph", { timeout: 30000 });
  const pendingKey = await scopedStorageKey(page.request, "provisa.graph.pending_query");
  await page.evaluate((k) => {
    localStorage.setItem(k, "MATCH (n:PetStore:Inquiries) RETURN n LIMIT 5");
  }, pendingKey);
  await page.reload({ timeout: 30000 });

  // Wait for cytoscape to initialize and have at least 2 nodes.
  // Use a long timeout: cold backend + Vite compilation can take >15s on first load.
  // 90s matches the pre-warm budget above — if DuckDB was cold the pre-warm takes up to 90s,
  // but after that the graph query should be fast.
  await page.waitForFunction(
    () => {
      const cy = (window as unknown as Record<string, unknown>).__cy as CyInstance | undefined;
      return cy != null && cy.nodes().length >= 2;
    },
    { timeout: 90000 },
  );

  // Collect node IDs (only root result nodes, not overlay nodes)
  const nodeIds = await page.evaluate(() => {
    const cy = (window as unknown as Record<string, unknown>).__cy as CyInstance;
    return cy.nodes().map((n) => n.id());
  });

  console.log("Node IDs:", nodeIds);
  expect(nodeIds.length).toBeGreaterThanOrEqual(2);

  const canvasBox = await page.locator(".gf-canvas").boundingBox();
  expect(canvasBox).not.toBeNull();

  async function openContextMenuForNode(nodeId: string) {
    // Nodes added to the graph start an animated layout (use-graph-layout.ts: 600 ms, 2 s when
    // aggressive), so a position read while it runs is not where the node ends up. And once the
    // children are shown they sit around their parent, so a click at the parent's centre can land
    // on a child drawn over it (the menu then opened for "Alice Nguyen", an employee). The click
    // goes to a point of the node no other node covers, read once the whole graph is at rest.
    const seen: { pos: { x: number; y: number } | null } = { pos: null };
    await expect
      .poll(
        async () => {
          const now = await page.evaluate((id) => {
            const cy = (window as unknown as Record<string, unknown>).__cy as CyInstance;
            const node = cy.$id(id);
            if (node.length === 0) return null;
            // The node's body, not its label: a label takes no clicks.
            const body = { includeLabels: false, includeOverlays: false };
            const own = node.renderedBoundingBox(body);
            const others = cy
              .nodes()
              .filter((n) => n.id() !== id)
              .map((n) => n.renderedBoundingBox(body));
            const cx = (own.x1 + own.x2) / 2;
            const cy0 = (own.y1 + own.y2) / 2;
            const rx = (own.x2 - own.x1) / 2;
            const ry = (own.y2 - own.y1) / 2;
            // Points of the body (the ellipse inside its box, which a round node fills), the
            // centre first, then rings outward.
            const points = [{ x: cx, y: cy0 }];
            for (const r of [0.25, 0.5, 0.7]) {
              for (let k = 0; k < 12; k += 1) {
                const a = (k * Math.PI) / 6;
                points.push({ x: cx + r * rx * Math.cos(a), y: cy0 + r * ry * Math.sin(a) });
              }
            }
            for (const p of points) {
              const covered = others.some(
                (b) => p.x >= b.x1 && p.x <= b.x2 && p.y >= b.y1 && p.y <= b.y2,
              );
              if (!covered) return p;
            }
            return null;
          }, nodeId);
          const last = seen.pos;
          seen.pos = now;
          return (
            now !== null &&
            last !== null &&
            Math.abs(now.x - last.x) < 0.5 &&
            Math.abs(now.y - last.y) < 0.5
          );
        },
        {
          message: `node ${nodeId} in cytoscape, at rest, with a point no other node covers`,
          timeout: 15000,
          intervals: [400],
        },
      )
      .toBe(true);
    const pos = seen.pos!;
    const x = canvasBox!.x + pos.x;
    const y = canvasBox!.y + pos.y;
    await page.mouse.click(x, y, { button: "right" });
    await page.waitForSelector(".gf-node-ctx-menu", { state: "visible", timeout: 5000 });
  }

  // Show children for first node
  await openContextMenuForNode(nodeIds[0]);
  const btn0 = page.locator(".gf-node-ctx-item", { hasText: /^Show children$/ }).first();
  const btn0Enabled = await btn0.isEnabled();
  if (!btn0Enabled) {
    // Node type has no child relationships — skip with a meaningful message
    test.skip(true, "First inquiry node has no child relationships configured");
    return;
  }
  await btn0.click();

  // Wait for first node's children to appear in overlayData.
  // 60s: the Pets children query may be queued behind other backend work; allow generous budget.
  await page.waitForFunction(
    () => {
      const od = (window as unknown as Record<string, unknown>).__overlayData as
        Map<string, unknown> | undefined;
      return od != null && Array.from(od.keys()).some((k) => k.endsWith(":children"));
    },
    { timeout: 60000 },
  );

  const keysAfterFirst = await getOverlayKeys(page);
  console.log("Overlay keys after first node:", keysAfterFirst);
  expect(keysAfterFirst.some((k) => k.endsWith(":children"))).toBe(true);

  // Wait for the cytoscape canvas to reflect the new children nodes before trying to click node 1.
  // __overlayData is updated in a React effect; the cytoscape DOM update runs in a subsequent
  // render cycle. Without this guard, we would read node 1's renderedPosition while the canvas
  // still shows only the original 5 query-result nodes, causing a misclick into empty space.
  await page.waitForFunction(
    () => {
      const cy = (window as unknown as Record<string, unknown>).__cy as CyInstance | undefined;
      return cy != null && cy.nodes().length > 5;
    },
    { timeout: 60000 },
  );

  // Show children for second node
  await openContextMenuForNode(nodeIds[1]);
  const btn1 = page.locator(".gf-node-ctx-item", { hasText: /^Show children$/ }).first();
  await btn1.click();

  // Wait for second node's children to be added (total :children entries should be 2)
  await page.waitForFunction(
    () => {
      const od = (window as unknown as Record<string, unknown>).__overlayData as
        Map<string, unknown> | undefined;
      if (!od) return false;
      return Array.from(od.keys()).filter((k) => k.endsWith(":children")).length >= 2;
    },
    { timeout: 60000 },
  );

  const keysAfterBoth = await getOverlayKeys(page);
  console.log("Overlay keys after both nodes:", keysAfterBoth);

  const childrenKeys = keysAfterBoth.filter((k) => k.endsWith(":children"));
  expect(childrenKeys.length).toBeGreaterThanOrEqual(2);

  // Verify the first node's children key is still present (the bug: it was removed)
  expect(childrenKeys.some((k) => k.startsWith(nodeIds[0]))).toBe(true);
  expect(childrenKeys.some((k) => k.startsWith(nodeIds[1]))).toBe(true);

  // Verify that children of BOTH nodes are actually rendered in cytoscape (not just in state).
  // The original bug: overlayEdges changes trigger a full cytoscape rebuild which wipes overlay
  // nodes from the canvas, and stale prevOverlayNodesRef prevents them from being re-added.
  const cyNodeCount = await page.evaluate(() => {
    const cy = (window as unknown as Record<string, unknown>).__cy as CyInstance;
    return cy.nodes().length;
  });
  // With both sets of children visible, there must be more nodes than the 5 initial query results
  expect(cyNodeCount).toBeGreaterThan(5);

  // Also verify the context menu for the first node still says "Hide children"
  await openContextMenuForNode(nodeIds[0]);
  const hideBtn = page.locator(".gf-node-ctx-item", { hasText: /^Hide children$/ }).first();
  await expect(hideBtn).toBeVisible();
  await page.keyboard.press("Escape");
});
