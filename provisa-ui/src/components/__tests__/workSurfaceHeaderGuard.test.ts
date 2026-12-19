// Copyright (c) 2026 Kenneth Stott
// Canary: a82749bb-e8ba-4dcf-b1f2-0ec75714f2d9
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 15: every work surface of lib/workSurfaces.ts has one header, the shared
// WorkSurfaceHeader (breadcrumb, status chip, primary action at the top right). This guard reads
// the app's route table and fails:
// - a work-surface route whose page draws no WorkSurfaceHeader, or more than one, unless its page
//   is still listed in NOT_YET_CONVERTED;
// - a NOT_YET_CONVERTED entry that is converted already, or names no work-surface page: the list
//   only shrinks, and each roll-out job takes its own pages off it;
// - an object management page that draws a WorkSurfaceHeader (it keeps the standard PageTitle);
// - a work-surface route the header cannot place in the navigation (its breadcrumb).

import { describe, it, expect } from "vitest";
import { readFileSync } from "node:fs";
import { relative } from "node:path";
import { WORK_SURFACE_FILES } from "../../lib/workSurfaces";
import { surfaceTrail } from "../surfaceTrail";
import { PAGE_ROUTES, SRC, appComponentFile, drawnClosure } from "./appRoutes";

/** Work-surface pages (route components, under src/) that still head themselves their own way.
 *  This list only shrinks. */
const NOT_YET_CONVERTED: readonly string[] = [
  "pages/McpExplorePage.tsx",
  "pages/context/OntologyPage.tsx",
  "pages/SchemaExplorer.tsx",
  "pages/DataProductsPage.tsx",
  "pages/context/ContextHealthPage.tsx",
  "pages/QueryPage.tsx",
  "pages/GraphPage.tsx",
  "pages/SqlPage.tsx",
  "pages/NlPage.tsx",
  "pages/GrpcPage.tsx",
  "pages/JsonApiPage.tsx",
  "pages/ODataPage.tsx",
  "pages/OpenApiPage.tsx",
  "pages/DataSciencePage.tsx",
];

const HEADER = /<WorkSurfaceHeader[\s/>]/g;

/** How many WorkSurfaceHeaders a page draws, over every file it draws. */
export function headersDrawn(sources: readonly string[]): number {
  return sources.reduce((n, src) => n + (src.match(HEADER)?.length ?? 0), 0);
}

const rel = (path: string) => relative(SRC, path);

const ROUTES = PAGE_ROUTES.map((r) => {
  const file = appComponentFile(r.component);
  const drawn = [...drawnClosure(file).keys()];
  return {
    path: r.path,
    page: rel(file),
    workSurface: drawn.some((f) => WORK_SURFACE_FILES.has(rel(f))),
    headers: headersDrawn(drawn.map((f) => readFileSync(f, "utf8"))),
  };
});
const SURFACES = ROUTES.filter((r) => r.workSurface);

describe("one header for every work surface (REQ-2277 rule 15)", () => {
  it("reads the work-surface routes", () => {
    expect(SURFACES.map((r) => r.path)).toEqual(
      expect.arrayContaining(["/explore", "/lineage", "/sql", "/data-products", "/python"]),
    );
  });

  it.each(SURFACES.map((r) => [r.path, r.page, r.headers]))(
    "%s (%s) draws one WorkSurfaceHeader",
    (_path, page, headers) => {
      if (NOT_YET_CONVERTED.includes(page as string)) return;
      expect(headers, `${page} draws ${headers} WorkSurfaceHeader(s)`).toBe(1);
    },
  );

  it("lists only work-surface pages that are not converted yet", () => {
    const surfacePages = new Set(SURFACES.map((r) => r.page));
    expect(NOT_YET_CONVERTED.filter((p) => !surfacePages.has(p))).toEqual([]);
    const converted = SURFACES.filter((r) => NOT_YET_CONVERTED.includes(r.page) && r.headers > 0);
    expect(
      converted.map((r) => r.page),
      "converted: take these off NOT_YET_CONVERTED",
    ).toEqual([]);
  });

  it("draws no WorkSurfaceHeader on an object management page", () => {
    expect(ROUTES.filter((r) => !r.workSurface && r.headers > 0).map((r) => r.path)).toEqual([]);
  });

  it.each(SURFACES.map((r) => [r.path]))("%s has a place in the navigation", (path) => {
    expect(() => surfaceTrail(path)).not.toThrow();
  });

  it("counts the headers a page draws", () => {
    expect(headersDrawn([`const x = <WorkSurfaceHeader status={s} action={a} />;`])).toBe(1);
    expect(
      headersDrawn([`<WorkSurfaceHeader\n  status={s}`, `<WorkSurfaceHeader action={a}/>`]),
    ).toBe(2);
    expect(headersDrawn([`import { WorkSurfaceHeader } from "./WorkSurfaceHeader";`])).toBe(0);
  });
});
