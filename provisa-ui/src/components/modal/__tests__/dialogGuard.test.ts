// Copyright (c) 2026 Kenneth Stott
// Canary: 6d2f8b14-9a3c-4e57-80b1-c5e7a2d9f063
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 4: every screen has a deep link, and so does every significant dialog (one that
// shows an object's detail, holds a multi-step task or is worth sharing); confirmations, pickers
// and one-field prompts have none. Rule 5: Polly reaches every screen and every significant dialog,
// through its deep link. This guard reads every dialog of the source (dialogIds.ts) and fails:
// - a dialog the inventory (dialogInventory.ts) does not classify, and an entry naming no dialog;
// - a significant dialog whose parameter is not named and read from the URL by the files it lists;
// - a route of the app's route table Polly's page table (provisa/api/mcp/polly_pages.py) has no row
//   for, and a significant dialog whose parameter Polly's row for its page (or, for a dialog the
//   shell draws on every page, the section said of every page) does not give.
// Every screen's own deep link is its route: the route table is the list of screens.

import { describe, it, expect } from "vitest";
import { existsSync, readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative, resolve } from "node:path";
import { dialogNames, dialogsOf } from "../dialogIds";
import { DIALOGS, isSignificant } from "../dialogInventory";
import { PAGE_ROUTES } from "../../__tests__/appRoutes";

const SRC = resolve(__dirname, "../../..");
const POLLY_PAGES = readFileSync(resolve(SRC, "../../provisa/api/mcp/polly_pages.py"), "utf8");

/** The one file that draws Mantine's Modal: the shared layout, no dialog of its own. */
const THE_LAYOUT = "components/modal/ModalLayout.tsx";

function componentFiles(dir: string, found: string[] = []): string[] {
  for (const name of readdirSync(dir)) {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) {
      if (name !== "__tests__" && name !== "__mocks__" && name !== "test-utils") {
        componentFiles(path, found);
      }
    } else if (name.endsWith(".tsx") && !name.includes(".test.")) {
      found.push(relative(SRC, path));
    }
  }
  return found;
}

/** Every dialog of the source, by the inventory's name for it. */
function sourceDialogs(): string[] {
  return componentFiles(SRC)
    .filter((f) => f !== THE_LAYOUT)
    .flatMap((f) => dialogNames(readFileSync(join(SRC, f), "utf8")).map((n) => `${f}::${n}`));
}

/** Polly's row for a route in polly_pages.py's PAGES: the text from its key to the next key. */
function pollyRow(route: string): string | null {
  const start = POLLY_PAGES.indexOf(`\n    "${route}": PollyPage(`);
  if (start === -1) return null;
  const next = POLLY_PAGES.slice(start + 1).search(/\n {4}"\/[^"]*": PollyPage\(|\n\}/);
  return POLLY_PAGES.slice(start, next === -1 ? undefined : start + 1 + next);
}

/** What Polly's system section says of every page (EVERY_PAGE in polly_pages.py). */
function everyPageSection(): string {
  const m = /\nEVERY_PAGE = \(([\s\S]*?)\n\)\n/.exec(POLLY_PAGES);
  expect(m, "polly_pages.py says what holds on every page (EVERY_PAGE)").not.toBeNull();
  return m![1];
}

/** Whether Polly's text gives the parameter as a query parameter to set. */
function givesParam(text: string, param: string): boolean {
  return new RegExp(`\\b${param}=`).test(text);
}

const FOUND = sourceDialogs();
const SIGNIFICANT = Object.entries(DIALOGS).flatMap(([name, entry]) =>
  isSignificant(entry) ? [{ name, link: entry.link }] : [],
);

describe("the dialog inventory (REQ-2277 rule 4)", () => {
  it("reads the dialogs of the source", () => {
    expect(FOUND.length).toBeGreaterThan(60);
    expect(FOUND).toContain("pages/tables/ProfileRunsModal.tsx::profileRunsModal.title");
  });

  it("classifies every dialog", () => {
    expect(FOUND.filter((name) => !(name in DIALOGS))).toEqual([]);
  });

  it("names only dialogs the source draws", () => {
    const found = new Set(FOUND);
    expect(Object.keys(DIALOGS).filter((name) => !found.has(name))).toEqual([]);
  });

  // REQ-2457: Polly's steps read the mark (confirmation.ts), so one without it is hers to answer.
  it("draws every confirmation, and nothing else, as one", () => {
    const drawn = componentFiles(SRC)
      .filter((f) => f !== THE_LAYOUT)
      .flatMap((f) =>
        dialogsOf(readFileSync(join(SRC, f), "utf8"))
          .filter((d) => d.confirmation)
          .map((d) => `${f}::${d.name}`),
      );
    const asks = Object.keys(DIALOGS).filter((name) => DIALOGS[name].kind === "confirm");
    expect([...new Set(drawn)].sort()).toEqual(asks.sort());
  });

  it.each(SIGNIFICANT.map((s) => [s.name, s.link]))(
    "%s reads its deep link from the URL",
    (_name, link) => {
      const sources = link.files.map((f) => {
        const path = join(SRC, f);
        expect(existsSync(path), `${f} does not exist`).toBe(true);
        return readFileSync(path, "utf8");
      });
      expect(
        sources.some((s) => s.includes(`"${link.param}"`)),
        `no file of ${link.files.join(", ")} names "${link.param}"`,
      ).toBe(true);
      expect(
        sources.some((s) => /\buse(SearchParams|DialogParam)\(/.test(s)),
        `no file of ${link.files.join(", ")} reads the URL`,
      ).toBe(true);
    },
  );

  it("gives significant dialogs of a page distinct parameters, unless they are one choice", () => {
    // Two dialogs may share a parameter only where its value says which is open (?review=).
    const byParam = new Map<string, string[]>();
    for (const s of SIGNIFICANT)
      byParam.set(s.link.param, [...(byParam.get(s.link.param) ?? []), s.name]);
    const shared = [...byParam].filter(([param, names]) => names.length > 1 && param !== "review");
    expect(shared).toEqual([]);
  });
});

describe("Polly reaches every screen and significant dialog (REQ-2277 rule 5)", () => {
  it.each(PAGE_ROUTES.map((r) => [r.path]))("%s has a row in Polly's page table", (path) => {
    expect(pollyRow(path), `polly_pages.py has no row for ${path}`).not.toBeNull();
  });

  it.each(SIGNIFICANT.map((s) => [s.name, s.link]))("Polly is given %s's deep link", (_n, link) => {
    if (link.routes === "every page") {
      expect(givesParam(everyPageSection(), link.param), `EVERY_PAGE gives no ${link.param}=`).toBe(
        true,
      );
      return;
    }
    for (const route of link.routes) {
      const row = pollyRow(route);
      expect(row, `polly_pages.py has no row for ${route}`).not.toBeNull();
      expect(givesParam(row!, link.param), `Polly's ${route} row gives no ${link.param}=`).toBe(
        true,
      );
    }
  });

  it("reads Polly's rows as polly_pages.py writes them", () => {
    expect(pollyRow("/tables")).toContain("profile=");
    expect(pollyRow("/no-such-page")).toBeNull();
    expect(givesParam("query parameters: discover=new", "discover")).toBe(true);
    expect(givesParam("the discover dialog", "discover")).toBe(false);
  });
});
