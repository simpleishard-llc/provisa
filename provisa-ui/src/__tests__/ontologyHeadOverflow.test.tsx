// Copyright (c) 2026 Kenneth Stott
// Canary: 723c773b-1c35-4f99-bda1-24eb5688f9f6
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// Maintainer 2026-11-28: the Ontology page's header commands (+ Term and the icons beside it) move
// into the header's (...) menu when the window narrows, as on every other page, instead of
// wrapping onto a line of their own. The header is the standard one: PageActions, each command
// a PageCommand with its description and documentation.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, within } from "../test-utils/render";
import i18n from "../i18n";
import { OntologyPage } from "../pages/context/OntologyPage";
import { RoutePageHelp } from "../components/RoutePageHelp";
import type { ListedGlossaryTerm } from "../api/glossary";

const t = i18n.getFixedT("en");

vi.mock("../components/graph3d/OntologyGraph", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../components/graph3d/OntologyGraph")>()),
  OntologySnippet: () => null,
}));
vi.mock("../api/glossary", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/glossary")>()),
  listGlossaryTerms: vi.fn(),
  fetchGlossaryTerm: vi.fn(),
  fetchGlossaryFindings: vi.fn(async () => []),
  listTermTables: vi.fn(async () => []),
}));
vi.mock("../components/admin/claimColumns", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../components/admin/claimColumns")>()),
  columnTerms: vi.fn(async () => new Map()),
}));
vi.mock("@mantine/notifications", () => ({ notifications: { show: vi.fn() } }));
vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({ capabilities: ["glossary_read", "glossary_rw"], actingRoles: "steward" }),
}));

import { listGlossaryTerms } from "../api/glossary";

const REVENUE: ListedGlossaryTerm = {
  id: 1,
  name: "Revenue",
  definition: "Money in.",
  calculation_method: null,
  is_abstract: false,
  deprecated: false,
  ref_count: 1,
  table_count: 0,
  identity_gap: false,
  related_to: 0,
  grounded_to: null,
  relationships: 0,
  findings: 0,
  status: "approved",
  status_reason: null,
  status_by: null,
  retire_on: null,
  export_excluded: false,
  retired: false,
  grounding: "grounded",
  agent_visible: true,
  domains: [],
};

/** The header's commands, in order. */
const COMMANDS = [
  "glossary-new-btn",
  "glossary-ontology-toggle",
  "glossary-imports-btn",
  "glossary-generate-menu",
];

// jsdom lays nothing out: the header is as wide as the test says, and each command in the row
// takes 100px, the (...) 40px (as PageActions.test.tsx measures it).
const header = { width: 0 };
const observers: ResizeObserverCallback[] = [];

class ResizeObserverMock {
  private readonly callback: ResizeObserverCallback;
  constructor(callback: ResizeObserverCallback) {
    this.callback = callback;
    observers.push(callback);
  }
  observe() {}
  unobserve() {}
  disconnect() {
    observers.splice(observers.indexOf(this.callback), 1);
  }
}

function rowWidth(head: HTMLElement): number {
  const row = head.querySelector<HTMLElement>(".page-actions");
  if (row === null) return 0;
  return [...row.children].reduce(
    (sum, c) => sum + ((c as HTMLElement).dataset.testid === "page-actions-more" ? 40 : 100),
    0,
  );
}

beforeEach(() => {
  observers.length = 0;
  vi.mocked(listGlossaryTerms).mockResolvedValue([REVENUE]);
  vi.stubGlobal("ResizeObserver", ResizeObserverMock);
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockImplementation(function (
    this: HTMLElement,
  ) {
    return this.classList.contains("page-header") ? header.width : 0;
  });
  vi.spyOn(HTMLElement.prototype, "scrollWidth", "get").mockImplementation(function (
    this: HTMLElement,
  ) {
    return this.classList.contains("page-header") ? Math.max(header.width, rowWidth(this)) : 0;
  });
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function resized(width: number) {
  header.width = width;
  act(() => {
    for (const callback of [...observers]) callback([], {} as ResizeObserver);
  });
}

/** The commands standing in the header's row, in order. */
function inRow(): string[] {
  return [...screen.getByTestId("page-actions").children]
    .map((c) => COMMANDS.find((id) => c.querySelector(`[data-testid='${id}']`) !== null))
    .filter((id): id is string => id !== undefined);
}

/** The commands moved into the (...) menu, in order. */
function inMenu(): string[] {
  const menu = screen.queryByTestId("page-actions-menu");
  if (menu === null) return [];
  return within(menu)
    .queryAllByTestId("page-command")
    .map((m) => COMMANDS.find((id) => m.querySelector(`[data-testid='${id}']`) !== null))
    .filter((id): id is string => id !== undefined);
}

async function openPage(width: number) {
  header.width = width;
  render(<OntologyPage />, { initialEntries: ["/context/ontology"] });
  await screen.findByTestId("glossary-item-1");
}

describe("the Ontology page header", () => {
  it("is the standard header: no title, the filter, and the commands in one row", async () => {
    await openPage(1000);
    const head = document.querySelector<HTMLElement>(".page-header")!;
    // REQ-2277 (amended 2026-12-24): no Data or Context page has a title.
    expect(screen.queryByTestId("page-title")).toBeNull();
    expect(head.firstElementChild).toBe(within(head).getByTestId("filter-line"));
    expect(within(head).getByTestId("glossary-search")).toBeInTheDocument();
    expect(inRow()).toEqual(COMMANDS);
    expect(screen.queryByTestId("page-actions-more")).toBeNull();
  });

  // REQ-2277 rule 8 (amended 2026-12-24): the page's one (?) help is at the foot of the section's
  // list, read from the registry for /context/ontology; it says what the glossary is for and when
  // adding a term by hand is warranted. The page itself draws no title and no help.
  it("explains what the glossary is for in the (?) help of the section's list", async () => {
    render(
      <>
        <OntologyPage />
        <RoutePageHelp placement="list" />
      </>,
      { initialEntries: ["/context/ontology"] },
    );
    await screen.findByTestId("glossary-item-1");
    const help = screen.getByRole("button", { name: "About this page" });
    expect(screen.queryByTestId("page-title")).toBeNull();
    expect(screen.getAllByRole("button", { name: "About this page" })).toHaveLength(1);
    fireEvent.click(help);
    const card = await screen.findByTestId("page-help-card");
    expect(card).toHaveTextContent(t("glossaryTab.purposeBody"));
    expect(card).toHaveTextContent(t("glossaryTab.purposeAdd"));
  });

  it("moves its commands from the end into the (...) menu when narrow, and back when wide", async () => {
    await openPage(260);
    // 2 commands (200px) and the (...) (40px) fit 260px; a third would not.
    expect(inRow()).toEqual(COMMANDS.slice(0, 2));
    expect(inMenu()).toEqual(COMMANDS.slice(2));
    resized(1000);
    expect(inRow()).toEqual(COMMANDS);
    expect(screen.queryByTestId("page-actions-more")).toBeNull();
    resized(30);
    expect(inRow()).toEqual([]);
    expect(inMenu()).toEqual(COMMANDS);
  });

  it("describes each command moved into the menu and links its documentation", async () => {
    await openPage(30);
    fireEvent.click(screen.getByTestId("page-actions-more"));
    const moved = within(screen.getByTestId("page-actions-menu")).getAllByTestId("page-command");
    expect(moved.map((m) => within(m).getByTestId("page-command-description").textContent)).toEqual(
      [
        t("pageCommands.addTerm"),
        t("pageCommands.ontologyView"),
        t("pageCommands.ontologyImports"),
        t("pageCommands.ontologyGenerate"),
      ],
    );
    for (const m of moved)
      expect(within(m).getByTestId("page-command-docs").getAttribute("href")).toMatch(
        /^\/docs\?page=ontology\/#/,
      );
  });

  it("opens the Ontology view from the (...) menu", async () => {
    await openPage(30);
    fireEvent.click(screen.getByTestId("page-actions-more"));
    fireEvent.click(screen.getByTestId("glossary-ontology-toggle"));
    expect(screen.getByTestId("glossary-ontology-toggle")).toHaveAttribute("aria-pressed", "true");
  });
});
