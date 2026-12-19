// Copyright (c) 2026 Kenneth Stott
// Canary: c67d3380-0eee-4fc0-871b-cf503c30d833
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 11: every list-and-detail page uses the one shared layout (SplitPane), and its
// detail panel collapses to an edge bar instead of closing. A page is on the layout when
//   - a page whose detail is named by the address (useRememberedDetail, useDetailParam) renders
//     SplitPane, not a list and a panel laid out by hand; and
//   - each SplitPane it renders gives `onDeleted` (the panel's item is gone) and no `onClose`,
//     the prop that made dismissing the panel close it and drop the selection.
// The files in NOT_YET_CONVERTED did neither before the rule. The list only shrinks: a file that
// meets the rule must leave it, and a new page that bypasses the layout fails.

import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative } from "node:path";
import { describe, expect, it } from "vitest";

const SRC = join(__dirname, "..", "..", "..");
/** The layout and the hooks themselves. */
const SHARED = ["components/list/SplitPane.tsx", "components/list/useDetailParam.ts"];

/** A hook that opens the page's detail for another file, which lays the page out. */
const LAID_OUT_IN: Record<string, string> = {
  "components/admin/useGlossaryPanel.ts": "components/admin/GlossaryTab.tsx",
};

/** The pages not yet on the layout, by what they still do. Only shrinks. */
const NOT_YET_CONVERTED: Readonly<Record<string, "closes" | "own-layout">> = {
  "components/admin/ClassificationKindsTab.tsx": "closes",
  "components/admin/ContainerRegistriesTab.tsx": "closes",
  "components/admin/DomainsTab.tsx": "closes",
  "components/admin/EnvironmentsTab.tsx": "closes",
  "components/admin/GlossaryTab.tsx": "own-layout",
  "components/admin/GrantEditor.tsx": "closes",
  "components/admin/OrgsTab.tsx": "closes",
  "components/admin/PackageRegistriesTab.tsx": "closes",
  "components/admin/PlatformRegionsTab.tsx": "closes",
  "components/admin/ScheduledTasks.tsx": "closes",
  "components/admin/SecretsTab.tsx": "closes",
  "components/admin/TagsTab.tsx": "closes",
  "components/admin/ontologyImport/OntologyImportsView.tsx": "closes",
  "components/admin/syncing/SyncingTab.tsx": "closes",
  "pages/CommandsPage.tsx": "closes",
  "pages/DataProductsPage.tsx": "closes",
  "pages/MetricsPage.tsx": "closes",
  "pages/ODataPage.tsx": "closes",
  "pages/RelationshipsPage.tsx": "closes",
  "pages/RequestsPage.tsx": "closes",
  "pages/SecurityPage.tsx": "closes",
  "pages/SourcesPage.tsx": "closes",
  "pages/TablesPage.tsx": "closes",
  "pages/TeamPage.tsx": "closes",
  "pages/context/EntitiesPage.tsx": "closes",
  "pages/context/SearchPage.tsx": "closes",
  "pages/library/LibraryPage.tsx": "closes",
  "pages/security/SecurityRlsPage.tsx": "closes",
};

function sources(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) return name === "__tests__" ? [] : sources(path);
    return /\.tsx?$/.test(name) && !/\.test\.tsx?$/.test(name) ? [path] : [];
  });
}

/** The text of a file with its comments taken out: a comment may name what it does not do. */
function code(path: string): string {
  return readFileSync(path, "utf8")
    .replace(/\/\*[\s\S]*?\*\//g, "")
    .replace(/(^|[^:])\/\/.*$/gm, "$1");
}

/**
 * The opening tags of every `<Tag ...>` element in `body`: each runs to the first `>` outside
 * the braces of its props, so an arrow function in a prop does not end it.
 */
function openingTags(body: string, tag: string): string[] {
  const out: string[] = [];
  const start = new RegExp(`<${tag}\\b`, "g");
  for (let m = start.exec(body); m !== null; m = start.exec(body)) {
    let depth = 0;
    let i = m.index + m[0].length;
    for (; i < body.length; i++) {
      const c = body[i];
      if (c === "{") depth++;
      else if (c === "}") depth--;
      else if (c === ">" && depth === 0) break;
    }
    out.push(body.slice(m.index, i + 1));
  }
  return out;
}

/** What keeps a file off the layout, or null when it is on it. */
function offence(body: string, layoutBody: string = body): "closes" | "own-layout" | null {
  const panes = openingTags(layoutBody, "SplitPane");
  const hasDetail = /\buse(RememberedDetail|DetailParam)\(/.test(body);
  if (hasDetail && panes.length === 0) return "own-layout";
  if (panes.some((tag) => /\bonClose=/.test(tag) || !/\bonDeleted=/.test(tag))) return "closes";
  return null;
}

const files = new Map(
  sources(SRC)
    .map((path) => [relative(SRC, path).split("\\").join("/"), path] as const)
    .filter(([rel]) => !SHARED.includes(rel)),
);
const text = new Map([...files].map(([rel, path]) => [rel, code(path)]));

/** Each file's offence; a hook's offence is charged to the file that lays its page out. */
const found = new Map<string, "closes" | "own-layout">();
for (const [rel, body] of text) {
  const layout = LAID_OUT_IN[rel];
  const charged = layout ?? rel;
  const what = offence(body, layout === undefined ? body : (text.get(layout) ?? ""));
  if (what !== null) found.set(charged, what);
}

describe("the list-and-detail rule fails what it is meant to fail", () => {
  it("reads an opening tag past an arrow function in a prop", () => {
    const src = `<SplitPane onDeleted={() => go()} title="x">{c}</SplitPane>`;
    expect(openingTags(src, "SplitPane")).toEqual([`<SplitPane onDeleted={() => go()} title="x">`]);
  });

  it("a panel that closes on dismiss", () => {
    expect(offence(`<SplitPane onClose={() => close()} list={l}>{c}</SplitPane>`)).toBe("closes");
    expect(offence(`<SplitPane list={l}>{c}</SplitPane>`)).toBe("closes");
    expect(offence(`<SplitPane onDeleted={() => d.close()} list={l}>{c}</SplitPane>`)).toBeNull();
  });

  it("a detail named by the address beside a list laid out by hand", () => {
    expect(
      offence(`const d = useRememberedDetail("x", ids); <div className="flex">{l}{p}</div>`),
    ).toBe("own-layout");
    expect(
      offence(
        `const d = useDetailParam("x"); <SplitPane onDeleted={d.close} list={l}>{c}</SplitPane>`,
      ),
    ).toBeNull();
  });
});

describe("every list-and-detail page uses the collapsing layout (REQ-2277 rule 11)", () => {
  it("no page bypasses the layout but those not yet converted", () => {
    const bypassing = [...found]
      .filter(([rel, what]) => NOT_YET_CONVERTED[rel] !== what)
      .map(([rel, what]) => `${rel}: ${what}`);
    expect(bypassing).toEqual([]);
  });

  it("each page not yet converted still is: the list only shrinks", () => {
    const stale = Object.entries(NOT_YET_CONVERTED)
      .filter(([rel, what]) => found.get(rel) !== what)
      .map(
        ([rel, what]) => `${rel}: listed as ${what}, found ${found.get(rel) ?? "on the layout"}`,
      );
    expect(stale).toEqual([]);
  });

  it("has a page on the layout", () => {
    const converted = [...text]
      .filter(([rel, body]) => !found.has(rel) && openingTags(body, "SplitPane").length > 0)
      .map(([rel]) => rel);
    expect(converted).toContain("components/admin/ReportsTab.tsx");
  });
});
