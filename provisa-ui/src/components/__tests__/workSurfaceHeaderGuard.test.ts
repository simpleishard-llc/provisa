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
// WorkSurfaceHeader: the page header every page has, with the status chip and the primary action at
// the right, no page title (amended 2026-12-24) and no breadcrumb. This guard fails:
// - a WorkSurfaceHeader that draws a PageTitle or a breadcrumb;
// and it reads the app's route table and fails:
// - a work-surface route whose page draws no WorkSurfaceHeader, or more than one, unless its page
//   is still listed in NOT_YET_CONVERTED;
// - a NOT_YET_CONVERTED entry that is converted already, or names no work-surface page: the list
//   only shrinks, and each roll-out job takes its own pages off it;
// - an object management page that draws a WorkSurfaceHeader (it keeps the standard page header);
// - a work-surface route the navigation cannot place.

import { describe, it, expect } from "vitest";
import { readFileSync } from "node:fs";
import { relative, resolve } from "node:path";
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

/** How a header's source breaks the one page head: outside div.page-header, a title, a breadcrumb. */
export function headFaults(source: string): string[] {
  const faults: string[] = [];
  if (!/className="page-header"/.test(source)) faults.push("no-page-header");
  if (/<(PageTitle|Title)[\s>]/.test(source)) faults.push("page-title");
  if (/<Breadcrumbs[\s/>]/.test(source)) faults.push("breadcrumb");
  return faults;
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

describe("the work surface header is the one page head (REQ-2277 rule 15)", () => {
  it("draws neither a page title nor a breadcrumb", () => {
    const source = readFileSync(resolve(SRC, "components/WorkSurfaceHeader.tsx"), "utf8");
    expect(headFaults(source)).toEqual([]);
  });

  it("fails a header with a title or a breadcrumb, or that is no page header", () => {
    expect(headFaults(`<div className="page-header"><Badge /><Group /></div>`)).toEqual([]);
    expect(
      headFaults(`<div className="page-header"><PageTitle icon={I}>{t}</PageTitle></div>`),
    ).toEqual(["page-title"]);
    expect(headFaults(`<Group><Title order={2}>{t}</Title><Badge /></Group>`)).toEqual([
      "no-page-header",
      "page-title",
    ]);
    expect(
      headFaults(`<div className="page-header"><Breadcrumbs><Text>{s}</Text></Breadcrumbs></div>`),
    ).toEqual(["breadcrumb"]);
  });
});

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
