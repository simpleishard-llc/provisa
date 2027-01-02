// Copyright (c) 2026 Kenneth Stott
// Canary: 38962fc0-29ed-4a67-868f-517683f81ddc
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A metric's panel shows every value of the metric under its form's labels, an empty one as "—".

import { beforeEach, describe, it, expect, vi } from "vitest";
import { render, screen, within } from "../../../test-utils/render";
import type { Metric, Tag, TagAssignment } from "../../../types/admin";

const auth = vi.hoisted(() => ({ capabilities: [] as string[] }));
vi.mock("../../../context/AuthContext", () => ({ useAuth: () => auth }));

const tagged = vi.hoisted(() => ({ tags: [] as unknown[], tagAssignments: [] as unknown[] }));
vi.mock("../../../hooks/useTagQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../hooks/useTagQueries")>()),
  useTags: () => ({ tags: tagged.tags }),
  useTagAssignments: () => ({ tagAssignments: tagged.tagAssignments, loading: false }),
}));

const keepFavorite = vi.hoisted(() => vi.fn(async (label: string) => ({ label })));
vi.mock("../../../hooks/useFavorites", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../hooks/useFavorites")>()),
  keepFavorite,
  useFavorites: () => ({ favorites: [], error: "" }),
}));

import { MetricDetailPanel } from "../MetricDetailPanel";

beforeEach(() => {
  auth.capabilities = [];
  tagged.tags = [];
  tagged.tagAssignments = [];
});

const revenue: Metric = {
  name: "revenue",
  expression: "SUM(orders.amount)",
  datatype: "decimal",
  description: "Booked revenue",
  aiContext: "Excludes refunds",
  visibleTo: ["analyst", "finance"],
  fromFact: "orders",
  term: "Revenue",
  dimensions: ["dim_pet.species", "dim_pet.breed_name"],
  domains: ["sales"],
  owners: ["ana", "ben"],
  public: false,
  termId: 7,
  factTableId: 1,
  listedDomains: ["sales"],
  expressionParts: [
    { text: "SUM(", tableId: null, column: null },
    { text: "orders", tableId: 1, column: null },
    { text: ".", tableId: null, column: null },
    { text: "amount", tableId: 1, column: "amount" },
    { text: ")", tableId: null, column: null },
  ],
  dimensionColumns: [
    { name: "dim_pet.species", tableId: 2, table: "dim_pet", column: "species", path: [] },
    { name: "dim_pet.breed_name", tableId: 2, table: "dim_pet", column: "breed_name", path: [] },
  ],
  dependentViews: [{ tableId: 9, name: "sales_by_month" }],
};

function fields(name: string): [string, string][] {
  return within(screen.getByTestId(`metric-read-${name}`))
    .queryAllByRole("term")
    .map((dt) => [dt.textContent ?? "", dt.nextElementSibling?.textContent ?? ""]);
}

const show = (m: Metric, outOfReach: string[] = [], readOnly = false) =>
  render(
    <MetricDetailPanel
      readOnly={readOnly}
      m={m}
      actingRole={null}
      outOfReach={outOfReach}
      onEdit={vi.fn()}
      onDuplicate={vi.fn()}
      onDelete={vi.fn()}
    />,
  );

describe("a metric's read view", () => {
  it("shows every value of the metric, under the form's labels", () => {
    show(revenue);
    expect(fields("revenue")).toEqual([
      ["Name", "revenue"],
      ["Expression", "SUM(orders.amount)"],
      ["Datatype", "decimal"],
      ["Description", "Booked revenue"],
      ["AI Context", "Excludes refunds"],
      ["Glossary term", "Revenue"],
      ["Tags", "—"],
      ["Source fact", "orders"],
      ["Domains", "sales"],
      ["Owner", "ana, ben"],
      ["Public", "No"],
      ["Dimensions", "dim_petspeciesbreed_name"],
      ["Visible to", "analyst, finance"],
      ["Dependent metric views", "sales_by_month"],
    ]);
  });

  it("lists a role-playing dimension once per path, readably (REQ-1319)", () => {
    const year = { tableId: 3, table: "dim_date", column: "year" };
    show({
      ...revenue,
      dimensionColumns: [
        { ...year, name: "order_date.dim_date.year", path: ["order_date"] },
        { ...year, name: "ship_date.dim_date.year", path: ["ship_date"] },
      ],
    });
    const listed = screen.getByTestId("metric-dimensions-revenue");
    expect([...listed.children].map((group) => group.textContent)).toEqual([
      "dim_date (order_date)year",
      "dim_date (ship_date)year",
    ]);
  });

  it("shows an empty value as a dash, and says what a missing fact or grant means", () => {
    show({
      ...revenue,
      datatype: null,
      description: null,
      aiContext: null,
      term: null,
      termId: null,
      fromFact: null,
      factTableId: null,
      visibleTo: null,
      dimensions: [],
      dimensionColumns: [],
      dependentViews: [],
      domains: [],
      owners: [],
      public: false,
    });
    const shown = Object.fromEntries(fields("revenue"));
    expect(shown["Datatype"]).toBe("—");
    expect(shown["Description"]).toBe("—");
    expect(shown["AI Context"]).toBe("—");
    expect(shown["Glossary term"]).toBe("—");
    expect(shown["Source fact"]).toBe("hand-authored");
    expect(shown["Dimensions"]).toBe("None");
    expect(shown["Domains"]).toBe("None");
    expect(shown["Owner"]).toBe("None");
    expect(shown["Visible to"]).toBe("not shown");
    expect(shown["Dependent metric views"]).toBe("—");
  });
});

// REQ-1319 (amended 2026-12-04): editing a metric needs the edit right in every one of its domains.
describe("a metric's Edit and Delete", () => {
  it("are offered when the user reaches every one of its domains", () => {
    show({ ...revenue, domains: ["sales", "finance"] });
    expect(screen.getByTestId("metric-detail-edit-revenue")).toBeEnabled();
    expect(screen.getByTestId("metric-detail-delete-revenue")).toBeEnabled();
  });

  it("are disabled while one of its domains is out of the user's reach", () => {
    show({ ...revenue, domains: ["sales", "finance"] }, ["finance"]);
    expect(screen.getByTestId("metric-detail-edit-revenue")).toBeDisabled();
    expect(screen.getByTestId("metric-detail-delete-revenue")).toBeDisabled();
    expect(screen.getByTestId("metric-detail-duplicate-revenue")).toBeEnabled();
  });
});

const LINKS: [what: string, right: string, text: string, href: string][] = [
  ["the glossary term", "glossary_read", "Revenue", "/context/ontology?term=7"],
  ["a domain", "org_settings", "sales", "/admin/domains?domain=sales"],
  ["the source fact", "table_registration", "orders", "/tables?table=1"],
  [
    "a column of the expression",
    "table_registration",
    "amount",
    "/tables?table=1&section=columns&column=amount",
  ],
  ["a dimension's table", "table_registration", "dim_pet", "/tables?table=2"],
  [
    "a dimension",
    "table_registration",
    "breed_name",
    "/tables?table=2&section=columns&column=breed_name",
  ],
  ["a role", "access_config", "finance", "/security/roles?role=finance"],
  ["a dependent view", "create_view", "sales_by_month", "/views?table=9"],
  ["a tag", "table_registration", "certified", "/admin/tags?tag=certified"],
];

// REQ-2259: each thing the panel names links to its own page, for a viewer who may open that page,
// on the Context page (read-only) and in the editor alike.
describe.each([false, true])("what a metric's panel names (read-only: %s)", (readOnly) => {
  beforeEach(() => {
    tagged.tags = [
      {
        id: "certified",
        description: "Certified",
        isSystem: false,
        derived: false,
        reasonPolicy: "optional",
        expiresPolicy: "hidden",
        paramPolicy: "none",
        copyToDerived: "never",
        sensitive: false,
        paramValues: [],
        requiresCitation: false,
        citations: [],
      } as unknown as Tag,
    ];
    tagged.tagAssignments = [
      {
        tagId: "certified",
        objectType: "metric",
        metricName: "revenue",
        citations: [],
      } as unknown as TagAssignment,
    ];
  });
  const read = () => within(screen.getByTestId("metric-read-revenue"));

  it.each(LINKS)("links %s with its page's right", (_what, right, text, href) => {
    auth.capabilities = [right];
    show(revenue, [], readOnly);
    for (const link of read().getAllByRole("link", { name: text })) {
      expect(link).toHaveAttribute("href", href);
    }
  });

  it.each(LINKS)("names %s as plain text without it", (_what, _right, text) => {
    show(revenue, [], readOnly);
    expect(read().getAllByText(text, { exact: false }).length).toBeGreaterThan(0);
    expect(read().queryAllByRole("link")).toEqual([]);
  });

  it("links nothing the server gave no id for, whatever the viewer's rights", () => {
    auth.capabilities = LINKS.map(([, right]) => right);
    tagged.tagAssignments = [];
    show(
      {
        ...revenue,
        termId: null,
        factTableId: null,
        listedDomains: [],
        expressionParts: [{ text: "SUM(orders.amount)", tableId: null, column: null }],
        dimensionColumns: [],
        dependentViews: [],
        visibleTo: ["*"],
      },
      [],
      true,
    );
    const linked = read().queryAllByRole("link");
    expect(linked.filter((a) => a.textContent !== "revenue")).toEqual([]);
  });

  it("links each role of a grant for several held together", () => {
    auth.capabilities = ["access_config"];
    show({ ...revenue, visibleTo: ["analyst+eu", "*"] }, [], readOnly);
    expect(
      read()
        .getAllByRole("link")
        .map((a) => a.getAttribute("href"))
        .filter((href) => href?.startsWith("/security")),
    ).toEqual(["/security/roles?role=analyst", "/security/roles?role=eu"]);
    expect(Object.fromEntries(fields("revenue"))["Visible to"]).toBe("analyst and eu, *");
  });

  it("opens a tag's assignment from the mark beside its name", async () => {
    show(revenue, [], readOnly);
    screen.getByTestId("tag-details-certified").click();
    expect(await screen.findByTestId("tag-detail-certified")).toBeInTheDocument();
  });
});

describe.each([false, true])("a metric's star (read-only: %s)", (readOnly) => {
  it("keeps the metric by its name (REQ-2425)", () => {
    show(revenue, [], readOnly);
    screen.getByTestId("metric-detail-favorite-revenue").click();
    expect(keepFavorite).toHaveBeenCalledWith("revenue", { kind: "metric", objectId: "revenue" });
    expect(screen.queryByTestId("metric-detail-edit-revenue") === null).toBe(readOnly);
  });
});
