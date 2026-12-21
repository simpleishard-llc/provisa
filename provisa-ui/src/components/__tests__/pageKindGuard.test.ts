// Copyright (c) 2026 Kenneth Stott
// Canary: 3d9b7e40-1f6a-4c25-8e0b-5a2c71f9d684
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 1: two kinds of page. Every page route of the app (App.tsx) is a work surface (its
// component is one of lib/workSurfaces.ts, the requirement's list) or an object management page.
// This guard fails:
// - a management page without the shared page anatomy's header: its title is the standard
//   PageTitle (pageHelpGuard proves a "title" placement draws one; pageHeaderGuard holds the header),
//   except a Data or Context page, which has no title and its (?) at the foot of the section's list
//   (maintainer 2026-12-15, laid out as Explore);
// - a bespoke control (a canvas, a graph, a 3D scene, a diagram, the GraphiQL editor) drawn by a
//   management page anywhere but inside a work surface embedded in it (EMBEDDED_WORK_SURFACES);
// - a hand-made form control (<button>, <input>, <textarea>, or a <select> not styled as the forms'
//   native select, className "form-select", which the shared form layout takes through
//   useRequiredFields' `native`) drawn by any page, outside the shared components that are the
//   standard ones, and, on a work surface, outside the part of it that is its bespoke control (a
//   file that draws the canvas, graph or scene itself, or one of SURFACE_CONTROLS).
// A page is followed into every component it draws through a local import.

import { describe, it, expect } from "vitest";
import { existsSync, readFileSync } from "node:fs";
import { dirname, relative, resolve } from "node:path";
import ts from "typescript";
import { EMBEDDED_WORK_SURFACES, WORK_SURFACE_FILES } from "../../lib/workSurfaces";
import { PAGE_HELP } from "../pageHelpRegistry";
import { activeGroupId } from "../navGroups";
import { PAGE_ROUTES, SRC, appComponentFile, drawnClosure } from "./appRoutes";

/** Pages of the app that are not console pages: the documentation reader and a new
 *  organisation's one-time welcome. Neither manages objects nor is a work surface. */
const NOT_CONSOLE_PAGES: Readonly<Record<string, string>> = {
  "/docs": "the product documentation, read in the app",
  "/welcome": "a new organisation's welcome, opened once when the organisation is made",
};

/** The shared components that are the standard controls, drawing native elements themselves. */
const STANDARD_COMPONENTS: Readonly<Record<string, string>> = {
  "components/list/ListTable.tsx": "the standard list: its sortable column heads",
  "components/VerticalNav.tsx": "the one vertical menu",
};

/** On a work surface, the files that are part of its bespoke control though they draw no canvas
 *  themselves, and why. */
const SURFACE_CONTROLS: Readonly<Record<string, string>> = {
  "plugins/table-view.tsx": "a GraphiQL plugin: drawn inside the GraphiQL editor, in its styles",
  "plugins/headers-quick-insert.tsx":
    "a GraphiQL plugin: drawn inside the GraphiQL editor, in its styles",
  "components/graph/GraphSidebar.tsx": "the graph's legend: a label pill highlights its nodes",
  "components/graph/SessionPills.tsx": "the graph's legend: a pill highlights its nodes",
  "components/graph/SparqlVocabularyPanel.tsx":
    "the graph's vocabulary legend: a pill highlights its nodes",
  "components/graph/canvas/ResultGraphControls.tsx": "the graph canvas's own layout controls",
  "components/canvas/CanvasTableCard.tsx": "a table card on the join canvas: its column ports",
  "components/sql-modeling/JoinCanvas.tsx": "the join canvas",
  "pages/sql/JoinCanvas.tsx": "the join canvas",
  "pages/tables/profile3d/Expandable3D.tsx": "a 3D plot's expand control, on the plot",
  "pages/tables/profile3d/relations/ProfileRelations.tsx": "the relations map's nodes",
  "pages/tables/profile3d/terrain/TerrainDetail.tsx": "the terrain plot's rows, each a ridge",
};

/** Libraries that draw a bespoke control. */
const BESPOKE_LIB =
  /(?:from\s*|import\()\s*["'](cytoscape[^"']*|elkjs[^"']*|three[^"']*|graphql-voyager[^"']*|mermaid|graphiql[^"']*|@graphiql\/[^"']*)["']/;
const RAW_TAGS = new Set(["button", "input", "select", "textarea"]);

function read(file: string): string {
  return readFileSync(file, "utf8");
}

/** The local non-component modules (.ts) a file imports. */
function localModules(file: string, source = read(file)): string[] {
  const out: string[] = [];
  for (const m of source.matchAll(/(?:from\s*|import\()\s*"(\.[^"]+)"/g)) {
    for (const candidate of [`${m[1]}.ts`, `${m[1]}/index.ts`]) {
      const path = resolve(dirname(file), candidate);
      if (existsSync(path)) {
        out.push(path);
        break;
      }
    }
  }
  return out;
}

const reachesLib = new Map<string, boolean>();
/** Whether a module, through the modules it imports, loads a bespoke library. */
function moduleReachesLib(file: string): boolean {
  const known = reachesLib.get(file);
  if (known !== undefined) return known;
  reachesLib.set(file, false);
  const found = BESPOKE_LIB.test(read(file)) || localModules(file).some(moduleReachesLib);
  reachesLib.set(file, found);
  return found;
}

/** Whether a component draws a bespoke control itself: it loads a bespoke library (directly or
 *  through its own modules) or draws a canvas. */
export function drawsBespoke(file: string, source = read(file)): boolean {
  return (
    BESPOKE_LIB.test(source) ||
    /<canvas[\s>]/.test(source) ||
    localModules(file, source).some(moduleReachesLib)
  );
}

/** The hand-made form controls in a source, as "line: <tag". */
export function rawControls(source: string): string[] {
  const sf = ts.createSourceFile("x.tsx", source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const found: string[] = [];
  const visit = (n: ts.Node): void => {
    if (ts.isJsxOpeningElement(n) || ts.isJsxSelfClosingElement(n)) {
      const tag = n.tagName.getText();
      const className = n.attributes.properties.find(
        (a): a is ts.JsxAttribute => ts.isJsxAttribute(a) && a.name.getText() === "className",
      )?.initializer;
      const formSelect =
        tag === "select" && className !== undefined && ts.isStringLiteral(className)
          ? /\bform-select\b/.test(className.text)
          : false;
      if (RAW_TAGS.has(tag) && !formSelect) {
        found.push(`${sf.getLineAndCharacterOfPosition(n.getStart()).line + 1}: <${tag}`);
      }
    }
    ts.forEachChild(n, visit);
  };
  visit(sf);
  return found;
}

const rel = (path: string) => relative(SRC, path);
const EMBEDDED = new Set(Object.keys(EMBEDDED_WORK_SURFACES).map((f) => resolve(SRC, f)));

interface Page {
  path: string;
  file: string;
  workSurface: boolean;
}

const PAGES: Page[] = PAGE_ROUTES.filter((r) => !(r.path in NOT_CONSOLE_PAGES)).map((r) => {
  const file = appComponentFile(r.component);
  return { path: r.path, file, workSurface: WORK_SURFACE_FILES.has(rel(file)) };
});
const MANAGEMENT = PAGES.filter((p) => !p.workSurface);

describe("two kinds of page (REQ-2277 rule 1)", () => {
  it("classifies every page: work surfaces and object management pages", () => {
    expect(MANAGEMENT.map((p) => p.path)).toEqual(
      expect.arrayContaining(["/sources", "/tables", "/relationships", "/security/roles"]),
    );
    expect(PAGES.filter((p) => p.workSurface).map((p) => p.path)).toEqual(
      expect.arrayContaining(["/explore", "/context/ontology", "/data-products", "/sql"]),
    );
    for (const path of Object.keys(NOT_CONSOLE_PAGES)) {
      expect(PAGE_ROUTES.map((r) => r.path)).toContain(path);
    }
    for (const file of [
      ...EMBEDDED,
      ...Object.keys(STANDARD_COMPONENTS).map((f) => resolve(SRC, f)),
    ]) {
      expect(existsSync(file), rel(file)).toBe(true);
    }
  });

  /** The sections whose management pages draw no title (maintainer 2026-12-15). */
  const UNTITLED_SECTIONS: readonly (string | null)[] = ["data", "context"];

  it.each(MANAGEMENT.map((p) => [p.path]))("%s draws the standard page title", (path) => {
    const untitled = UNTITLED_SECTIONS.includes(activeGroupId(path));
    expect(PAGE_HELP[path]?.placement, `${path}: its header's head is the section's`).toBe(
      untitled ? "list" : "title",
    );
  });

  it("draws no bespoke control on a management page outside an embedded work surface", () => {
    const found: string[] = [];
    for (const page of MANAGEMENT) {
      for (const [file, chain] of drawnClosure(page.file, EMBEDDED)) {
        if (drawsBespoke(file)) found.push(`${page.path}: ${chain.map(rel).join(" > ")}`);
      }
    }
    expect(found).toEqual([]);
  });

  it("draws no hand-made form control on any page", () => {
    const found = new Set<string>();
    for (const page of PAGES) {
      for (const [file, chain] of drawnClosure(
        page.file,
        page.workSurface ? new Set() : EMBEDDED,
      )) {
        const name = rel(file);
        if (name in STANDARD_COMPONENTS) continue;
        if (page.workSurface && (name in SURFACE_CONTROLS || drawsBespoke(file))) continue;
        const hits = rawControls(read(file));
        if (hits.length > 0) found.add(`${chain.map(rel).join(" > ")} [${hits.join(", ")}]`);
      }
    }
    expect([...found]).toEqual([]);
  });

  it("fails a bespoke control and a hand-made control", () => {
    expect(drawsBespoke("x.tsx", `import cytoscape from "cytoscape";`)).toBe(true);
    expect(drawsBespoke("x.tsx", `const X = () => <canvas ref={r} />;`)).toBe(true);
    expect(drawsBespoke("x.tsx", `import { Button } from "@mantine/core";`)).toBe(false);
    expect(
      rawControls(`const X = () => (\n  <div>\n    <select value={v}>\n</select></div>);`),
    ).toEqual(["3: <select"]);
    expect(rawControls(`const X = () => <input type="file" hidden />;`)).toEqual(["1: <input"]);
    // The forms' native select is the standard one (useRequiredFields' native).
    expect(rawControls(`const X = () => <select className="form-select" value={v} />;`)).toEqual(
      [],
    );
    expect(rawControls(`const X = () => <Button onClick={f}>Go</Button>;`)).toEqual([]);
  });
});
