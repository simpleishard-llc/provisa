// Copyright (c) 2026 Kenneth Stott
// Canary: 3a07938b-e076-429f-becd-45fa11cb39b0
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 (THE SECOND LEVEL IS A LEFT LIST): the open section's pages in a list at the left, one
// component for every section. Explore's is narrow on every page, the others' full width; a person
// widens or narrows it, kept per section.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "../test-utils/render";
import { SectionNav } from "../components/SectionNav";
import { NAV_GROUPS } from "../components/navGroups";

const auth = {
  loading: false,
  capabilities: [] as string[],
  demonstrated: [] as string[],
  billing: false,
  activeOrgId: null as string | null,
};
vi.mock("../context/AuthContext", () => ({ useAuth: () => auth }));

const EVERY_RIGHT = [
  ...new Set(
    NAV_GROUPS.flatMap((g) => g.items.flatMap((i) => [i.capability, i.andCapability])).filter(
      (c) => c !== null && c !== undefined,
    ),
  ),
];

beforeEach(() => {
  auth.capabilities = EVERY_RIGHT;
  auth.billing = false;
  localStorage.clear();
});

function listAt(path: string) {
  const { unmount } = render(<SectionNav />, { initialEntries: [path] });
  return { list: screen.getByTestId("section-nav"), unmount };
}
const hrefs = (list: HTMLElement) =>
  within(list)
    .getAllByRole("link")
    .map((a) => a.getAttribute("href"));
const pagesOf = (id: string) => NAV_GROUPS.find((g) => g.id === id)!.items;
/** The list's links in runs, a divider (an hr or separator) ending each run. */
function runsOf(list: HTMLElement): string[][] {
  const pages = list.querySelector(".section-nav__pages")!;
  const runs: string[][] = [[]];
  for (const el of pages.querySelectorAll("a, hr, [role='separator']")) {
    if (el.matches("hr, [role='separator']")) runs.push([]);
    else runs.at(-1)!.push(el.getAttribute("href")!);
  }
  return runs;
}

describe("the section's list", () => {
  it.each(["data", "security", "explore", "context"])(
    "lists %s's pages in their order, the open one current",
    (id) => {
      const pages = pagesOf(id).map((i) => i.to);
      const { list } = listAt(pages[1]);
      expect(list).toHaveAttribute("data-section", id);
      expect(hrefs(list)).toEqual(pages);
      const current = within(list)
        .getAllByRole("link")
        .filter((a) => a.getAttribute("aria-current") === "page");
      expect(current.map((a) => a.getAttribute("href"))).toEqual([pages[1]]);
    },
  );

  it("offers only the pages the person's rights open", () => {
    auth.capabilities = ["table_registration"];
    expect(hrefs(listAt("/tables").list)).toEqual(["/tables", "/commands"]);
  });

  it.each(["/data-products", "/admin/billing", "/docs"])("is not drawn on %s", (path) => {
    render(<SectionNav />, { initialEntries: [path] });
    expect(screen.queryByTestId("section-nav")).toBeNull();
  });

  it("is narrow on every Explore page and full width on every page of the others", () => {
    for (const group of NAV_GROUPS) {
      for (const item of group.items) {
        const { list, unmount } = listAt(item.to);
        expect(list.dataset.width, item.to).toBe(group.id === "explore" ? "narrow" : "full");
        unmount();
      }
    }
  });

  it("draws an icon with its name in both widths", () => {
    for (const path of ["/graph", "/tables"]) {
      const { list, unmount } = listAt(path);
      for (const link of within(list).getAllByRole("link")) {
        expect(link.querySelector("svg")).not.toBeNull();
        expect(link.querySelector(".section-nav__name")).not.toHaveTextContent(/^$/);
      }
      unmount();
    }
  });

  it("groups Explore as asking, query languages, APIs and notebooks", () => {
    const { list } = listAt("/graph");
    const groups = within(list).getAllByRole("group");
    expect(groups.map((g) => g.getAttribute("aria-label"))).toEqual([
      "Ask",
      "Query languages",
      "APIs",
      "Notebooks",
    ]);
    expect(hrefs(groups[1])).toEqual(["/query", "/graph", "/sparql", "/sql"]);
  });

  // REQ-1559 (amended 2026-12-19, DATA RAIL DIVIDERS): Sources, Tables and Relations; Views,
  // Metrics and Commands; Lineage, a divider between each, in both widths.
  it.each([true, false])("divides Data after Relations and after Commands (full: %s)", (full) => {
    const { list } = listAt("/tables");
    if (!full) fireEvent.click(screen.getByRole("button", { name: "Narrow the list" }));
    expect(list).toHaveAttribute("data-width", full ? "full" : "narrow");
    expect(runsOf(list)).toEqual([
      ["/sources", "/tables", "/relationships"],
      ["/views", "/metrics", "/commands"],
      ["/lineage"],
    ]);
  });

  // REQ-1559 (amended 2026-12-19, ADMIN RAIL GROUPS): organization; engines and runtime (Spark
  // cluster moved up into it); security; platform and deployment; model setup; monitoring.
  // Federation is the installed deployment's entry and Org engine the hosted one's.
  it.each([false, true])("divides Admin into its six groups (hosted: %s)", async (hosted) => {
    auth.billing = hosted;
    const { list } = listAt("/admin/orgs");
    await within(list).findByRole("link", { name: "Spark cluster" });
    await waitFor(() =>
      expect(runsOf(list)).toEqual([
        ["/admin/orgs", "/team", "/admin/overview", "/admin/domains", "/admin/environments"],
        [
          "/admin/cache",
          "/admin/scheduled-tasks",
          hosted ? "/admin/org-engine" : "/admin/federation-engine",
          "/admin/spark-cluster",
        ],
        ["/admin/security", "/admin/secrets", "/admin/my-secrets"],
        [
          "/admin/email",
          "/admin/maintenance",
          "/admin/deployment-settings",
          "/admin/platform",
          "/admin/ai-models",
          "/admin/package-registries",
          "/admin/container-registries",
        ],
        ["/admin/import", "/admin/tags", "/admin/classification-kinds"],
        [
          "/admin/reports",
          "/admin/observability",
          "/admin/platform-observability",
          "/admin/requests",
        ],
      ]),
    );
  });

  // A divider shows only between groups that each have an entry the reader can see: no divider
  // leads or ends the list, and a group with none of the reader's entries leaves no second one.
  it.each([
    [[], [["/admin/my-secrets"], ["/admin/requests"]]],
    [
      ["observability"],
      [
        ["/admin/overview"],
        ["/admin/my-secrets"],
        ["/admin/reports", "/admin/observability", "/admin/requests"],
      ],
    ],
  ])("divides only the Admin groups %j can see", async (rights, expected) => {
    auth.capabilities = rights;
    const { list } = listAt("/admin/requests");
    await within(list).findByRole("link", { name: "Requests" });
    await waitFor(() => expect(runsOf(list)).toEqual(expected));
  });

  // REQ-1559 (amended 2026-12-19, CONTEXT RAIL GROUPS): Context Health; Glossary, Ontology,
  // Metrics, Entities; Tags, Classification; Documents, Search, Context Sync.
  it.each([true, false])("divides Context into its four groups (full: %s)", (full) => {
    const { list } = listAt("/context/health");
    if (!full) fireEvent.click(screen.getByRole("button", { name: "Narrow the list" }));
    expect(list).toHaveAttribute("data-width", full ? "full" : "narrow");
    expect(runsOf(list)).toEqual([
      ["/context/health"],
      ["/context/glossary", "/context/ontology", "/context/metrics", "/context/entities"],
      ["/context/tags", "/context/classification"],
      ["/context/documents", "/context/search", "/context/sync"],
    ]);
  });

  it.each([
    [
      ["glossary_read"],
      [
        ["/context/health"],
        ["/context/glossary", "/context/ontology", "/context/metrics", "/context/entities"],
        ["/context/tags", "/context/classification"],
        ["/context/documents"],
      ],
    ],
    [["catalog_read"], [["/context/search"]]],
    [["catalog_read", "org_settings"], [["/context/search", "/context/sync"]]],
  ])("divides only the Context groups %j can see", (rights, expected) => {
    auth.capabilities = rights;
    const { list } = listAt("/context/search");
    expect(runsOf(list)).toEqual(expected);
  });

  it("keeps a widened or narrowed list for its section alone", () => {
    const explore = listAt("/graph");
    fireEvent.click(screen.getByRole("button", { name: "Widen the list" }));
    expect(explore.list).toHaveAttribute("data-width", "full");
    explore.unmount();

    const data = listAt("/tables");
    expect(data.list).toHaveAttribute("data-width", "full");
    fireEvent.click(screen.getByRole("button", { name: "Narrow the list" }));
    expect(data.list).toHaveAttribute("data-width", "narrow");
    data.unmount();

    const again = listAt("/sql");
    expect(again.list).toHaveAttribute("data-width", "full");
    again.unmount();
    const context = listAt("/context/health");
    expect(context.list).toHaveAttribute("data-width", "full");
    context.unmount();
    expect(listAt("/sources").list).toHaveAttribute("data-width", "narrow");
  });

  it("shows a long name short when narrow, the link still named in full", () => {
    const { list } = listAt("/relationships");
    const link = within(list).getByRole("link", { name: "Relationships" });
    expect(link).toHaveTextContent("Relationships");
    fireEvent.click(screen.getByRole("button", { name: "Narrow the list" }));
    expect(within(list).getByRole("link", { name: "Relationships" })).toHaveTextContent(
      /^Relations$/,
    );
  });

  it("carries the page help of a work surface with no page title, and no other's", () => {
    const sql = listAt("/sql");
    expect(within(sql.list).getByTestId("page-help")).toBeInTheDocument();
    sql.unmount();
    expect(within(listAt("/tables").list).queryByTestId("page-help")).toBeNull();
  });
});
