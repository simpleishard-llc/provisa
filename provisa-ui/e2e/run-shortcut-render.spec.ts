// Copyright (c) 2026 Kenneth Stott
// Canary: 3f0c1b7e-5d8a-4e62-9a14-7c2b8e6d4f19
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 17: the SQL Run, gRPC Send and JSON:API Run buttons show their shortcut in the
// viewer's OS key names, at 1280 and 1900 wide, with nothing pushing the page wider than the
// window.

import { test, expect } from "./coverage";

const SHOTS = process.env.PROVISA_RENDER_DIR;

const SURFACES: readonly [string, string, string][] = [
  ["sql", "/sql", "sql-run"],
  ["grpc", "/grpc?role=admin", "grpc-send-btn"],
  ["jsonapi", "/jsonapi?role=admin", "jsonapi-run-button"],
];

for (const width of [1280, 1900]) {
  for (const [name, url, testId] of SURFACES) {
    test(`the ${name} run button shows its shortcut at ${width}px`, async ({ page }) => {
      await page.setViewportSize({ width, height: 900 });
      await page.goto(url);
      const run = page.getByTestId(testId).first();
      await expect(run).toBeVisible({ timeout: 30_000 });
      const mac = await page.evaluate(() => /Mac|iPhone|iPad/i.test(navigator.userAgent));
      await expect(run).toContainText(mac ? "⌘⏎" : "Ctrl+Enter");
      await expect(run).toHaveAttribute(
        "aria-keyshortcuts",
        mac ? "Meta+Enter" : "Control+Enter",
      );
      const overflow = await page.evaluate(
        () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
      );
      expect(overflow).toBeLessThanOrEqual(0);
      if (SHOTS) await page.screenshot({ path: `${SHOTS}/${name}-run-shortcut-${width}.png` });
    });
  }
}
