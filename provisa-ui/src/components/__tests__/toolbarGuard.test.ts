// Copyright (c) 2026 Kenneth Stott
// Canary: cb98298e-5b4d-4167-9103-a62161cf5722
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A toolbar reads the same way everywhere: its named controls first, then its icon-only buttons,
// then its (?) help last; and an icon-only button is borderless (subtle, transparent, or light for a
// toggle while it is on). This guard reads every component's TSX (toolbarRules.ts). The files below
// still hold bordered icon buttons from before the rule; the list only shrinks, so a new one fails.

import { describe, it, expect } from "vitest";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative, resolve } from "node:path";
import { checkToolbarRules, type ToolbarViolation } from "./toolbarRules";

const SRC = resolve(__dirname, "../..");

/** The icon-only buttons drawn filled or bordered on purpose, and why: each file's count. */
const DELIBERATE: Readonly<Record<string, [number, string]>> = {
  "components/ChatPanel.tsx": [
    2,
    "Polly's launcher floats over every page and must stand out from it; the mic fills red " +
      "only while it is listening, so a reader sees it is recording",
  ],
  "components/graph/QueryBar.tsx": [
    1,
    "Run is the query bar's send: the one filled button, as a chat's send is",
  ],
  "pages/NlPage.tsx": [1, "the question box's send: its one filled button, as a chat's send is"],
  "components/collapsible/SidePanel.tsx": [
    1,
    "a side panel's hide handle sits on the panel's edge, and its border is what shows it there",
  ],
  "components/sql-modeling/SchemaSidebar.tsx": [
    1,
    "the sidebar's collapse handle sits on the panel's edge, and its border is what shows it there",
  ],
  "pages/sql/SchemaBrowser.tsx": [
    1,
    "the browser's collapse handle sits on the panel's edge, and its border is what shows it there",
  ],
};

function componentFiles(dir: string): string[] {
  const out: string[] = [];
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) {
      if (name !== "__tests__" && name !== "node_modules") out.push(...componentFiles(p));
    } else if (name.endsWith(".tsx") && !name.includes(".test.")) {
      out.push(relative(SRC, p));
    }
  }
  return out;
}

const found = componentFiles(SRC).map((file) => ({
  file,
  violations: checkToolbarRules(file, readFileSync(join(SRC, file), "utf8")),
}));
const of = (rule: ToolbarViolation["rule"]) =>
  found
    .map(({ file, violations }) => ({ file, hits: violations.filter((v) => v.rule === rule) }))
    .filter(({ hits }) => hits.length > 0);

describe("the toolbar rules fail what they are meant to fail", () => {
  const rules = (source: string) => checkToolbarRules("Sample.tsx", source).map((v) => v.rule);
  /** One documented command of a PageActions. */
  const cmd = (inner: string) =>
    `<PageCommand description={t("d")} docs="p/">${inner}</PageCommand>`;

  it("a bordered or filled icon-only button, but not a borderless one", () => {
    expect(rules(`const x = <ActionIcon variant="default" aria-label="a" />;`)).toEqual([
      "bordered-icon-button",
    ]);
    expect(rules(`const x = <ActionIcon aria-label="a" />;`)).toEqual(["bordered-icon-button"]);
    expect(rules(`const x = <ActionIcon variant={on ? "filled" : "subtle"} />;`)).toEqual([
      "bordered-icon-button",
    ]);
    expect(
      rules(`const x = <ActionIcon variant={mode === "tree" ? "light" : "subtle"} />;`),
    ).toEqual([]);
    expect(rules(`const x = <ActionIcon variant="transparent" />;`)).toEqual([]);
  });

  it("leaves a panel head's actions to the head's own style", () => {
    expect(
      rules(`const x = <PanelActions><ActionIcon aria-label="edit" /></PanelActions>;`),
    ).toEqual([]);
    expect(
      rules(`const x = <PanelHeadStyle><ActionIcon aria-label="close" /></PanelHeadStyle>;`),
    ).toEqual([]);
  });

  it("a named control after an icon one, or anything after the help", () => {
    const bar = (inner: string) => `const x = <Group className="p3d-toolbar">${inner}</Group>;`;
    expect(rules(bar(`<ActionIcon variant="subtle" /><Button>Go</Button>`))).toEqual([
      "toolbar-order",
    ]);
    expect(
      rules(bar(`<HelpBubble title="t" docs="d/" /><ExpandButton onClick={f} testId="e" />`)),
    ).toEqual(["toolbar-order"]);
    expect(
      rules(
        bar(
          `<SegmentedControl data={[]} /><Tip text="t"><Button>Reset</Button></Tip>` +
            `{q && <OpenAsQuery query={q} />}<ExpandButton onClick={f} testId="e" />` +
            `<HelpBubble title="t" target={<ActionIcon variant="subtle" />} /><HelpBubble title="?" docs="d/" />`,
        ),
      ),
    ).toEqual([]);
  });

  it("reads a page's (?) help as help, last", () => {
    const bar = (inner: string) => `const x = <Group data-toolbar>${inner}</Group>;`;
    const help = `<PageHelp title="t" docs={d} />`;
    expect(rules(bar(`${help}<Button>Add</Button>`))).toEqual(["toolbar-order"]);
    expect(rules(bar(`${help}<ExpandButton onClick={f} testId="e" />`))).toEqual(["toolbar-order"]);
    expect(rules(bar(`<Button>Add</Button>${help}`))).toEqual([]);
  });

  it("reads a group marked data-toolbar as a toolbar", () => {
    expect(
      rules(`const x = <Group data-toolbar><OntologyToggle open /><Button>Term</Button></Group>;`),
    ).toEqual(["toolbar-order"]);
  });

  it("a filter inside a toolbar, but not one in the page header beside it", () => {
    expect(
      rules(
        `const x = <Group data-toolbar><FilterInput value={q} onChange={f} /><Button>Add</Button></Group>;`,
      ),
    ).toEqual(["filter-in-toolbar"]);
    expect(
      rules(
        `const x = <div className="page-actions"><Group><FilterInput value={q} onChange={f} /></Group></div>;`,
      ),
    ).toEqual(["filter-in-toolbar"]);
    expect(
      rules(
        `const x = <div className="page-header"><PageTitle>T</PageTitle><FilterInput value={q} onChange={f} />` +
          `<div className="page-actions"><Button>+ Table</Button></div></div>;`,
      ),
    ).toEqual([]);
  });

  it("a page header with two (?) helps, but not one with its title's alone", () => {
    expect(
      rules(
        `const x = <div className="page-header"><PageTitle icon={I}>T</PageTitle>` +
          `<PageActions>${cmd(`<Button>Add</Button>`)}${cmd(`<HelpBubble title="t" docs="d/" />`)}` +
          `</PageActions></div>;`,
      ),
    ).toEqual(["second-page-help"]);
    expect(
      rules(
        `const x = <div className="page-header"><h2>T</h2><PageHelp title="a" docs={d} />` +
          `<div className="page-actions"><HelpBubble title="b" docs="d/" /></div></div>;`,
      ),
    ).toEqual(["second-page-help"]);
    expect(
      rules(
        `const x = <div className="page-header"><PageTitle icon={I}>T</PageTitle>` +
          `<PageActions>${cmd(`<Button>Add</Button>`)}` +
          `${cmd(`<HelpBubble title="t" target={<ActionIcon variant="subtle" />} />`)}` +
          `</PageActions></div>;`,
      ),
    ).toEqual([]);
  });

  it("reads the shared PageActions as a toolbar", () => {
    expect(
      rules(
        `const x = <PageActions>${cmd(`<HelpBubble title="t" docs="d/" />`)}` +
          `${cmd(`<Button>Add</Button>`)}</PageActions>;`,
      ),
    ).toEqual(["toolbar-order"]);
  });

  it("a PageActions command that is no PageCommand, or has no description or literal docs", () => {
    const actions = (inner: string) => `const x = <PageActions>${inner}</PageActions>;`;
    expect(rules(actions(`<Button>Add</Button>`))).toEqual(["command-without-docs"]);
    expect(rules(actions(`{ok && <Button>Add</Button>}`))).toEqual(["command-without-docs"]);
    expect(
      rules(actions(`<PageCommand description={t("d")}><Button>Add</Button></PageCommand>`)),
    ).toEqual(["command-without-docs"]);
    expect(rules(actions(`<PageCommand docs="p/"><Button>Add</Button></PageCommand>`))).toEqual([
      "command-without-docs",
    ]);
    expect(
      rules(
        actions(
          `<PageCommand description={t("d")} docs={target}><Button>Add</Button></PageCommand>`,
        ),
      ),
    ).toEqual(["command-without-docs"]);
    expect(
      rules(
        actions(
          `{ok && ${cmd(`<Button>Add</Button>`)}}{on ? ${cmd(`<Button>A</Button>`)} : ` +
            `${cmd(`<Button>B</Button>`)}}<CapabilityGate capability="c">` +
            `${cmd(`<Button>C</Button>`)}</CapabilityGate>`,
        ),
      ),
    ).toEqual([]);
    expect(
      rules(actions(`<CapabilityGate capability="c"><Button>C</Button></CapabilityGate>`)),
    ).toEqual(["command-without-docs"]);
  });

  it("a (?) help with no docs target, but not an icon's own card", () => {
    expect(rules(`const x = <HelpBubble title="t" />;`)).toEqual(["help-without-docs"]);
    expect(rules(`const x = <PageHelp title="t" />;`)).toEqual(["help-without-docs"]);
    expect(rules(`const x = <HelpBubble title="t" docs="p/" />;`)).toEqual([]);
    expect(rules(`const x = <HelpBubble title="t" target={<Text>a</Text>} />;`)).toEqual([]);
  });

  it("reads a page's head actions as a toolbar too", () => {
    expect(
      rules(
        `const x = <div className="page-actions"><HelpBubble title="t" docs="d/" /><Button>Add</Button></div>;`,
      ),
    ).toEqual(["toolbar-order"]);
  });
});

describe("every list page's filter", () => {
  it("sits in its page header, where it grows, not inside a toolbar", () => {
    const wrong = of("filter-in-toolbar").map(
      ({ file, hits }) => `${file}: ${hits.map((v) => `line ${v.line}`).join("; ")}`,
    );
    expect(wrong).toEqual([]);
  });
});

describe("every page header", () => {
  it("draws one (?) help, its title's", () => {
    const wrong = of("second-page-help").map(
      ({ file, hits }) => `${file}: ${hits.map((v) => `line ${v.line}`).join("; ")}`,
    );
    expect(wrong).toEqual([]);
  });
});

describe("every page command and every (?) help", () => {
  it("names its documentation (maintainer 2026-11-28)", () => {
    const wrong = [...of("command-without-docs"), ...of("help-without-docs")].map(
      ({ file, hits }) => `${file}: ${hits.map((v) => `line ${v.line} ${v.detail}`).join("; ")}`,
    );
    expect(wrong).toEqual([]);
  });
});

describe("every toolbar", () => {
  it("puts its named controls first, its icon buttons next and its help last", () => {
    const wrong = of("toolbar-order").map(
      ({ file, hits }) => `${file}: ${hits.map((v) => `line ${v.line} ${v.detail}`).join("; ")}`,
    );
    expect(wrong).toEqual([]);
  });
});

describe("every icon-only button", () => {
  it("is borderless, but for the few drawn filled or bordered on purpose", () => {
    expect(
      Object.fromEntries(of("bordered-icon-button").map((f) => [f.file, f.hits.length])),
    ).toEqual(Object.fromEntries(Object.entries(DELIBERATE).map(([f, [count]]) => [f, count])));
  });
});
