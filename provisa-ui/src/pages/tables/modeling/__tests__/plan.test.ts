// Copyright (c) 2026 Kenneth Stott
// Canary: 7d3c5e10-2b8f-4c61-9a0e-3f1b6d2a8c47
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2199: what a star schema's and a Data Vault's answers become in Provisa's primitives, under
// each method's conventional names and with first-draft descriptions, and how the plan is created
// through the entity/fact API.

import { describe, expect, it, vi } from "vitest";
import i18n from "../../../../i18n";
import {
  conventionalName,
  createPlan,
  planStar,
  planVault,
  registrationInput,
  type PlannedEntity,
  type PlannedFact,
  type StarAnswers,
  type VaultAnswers,
} from "../plan";

const t = i18n.t.bind(i18n);

const STAR: StarAnswers = {
  process: "Order fulfillment",
  domainId: "sales",
  source: "sales.order_lines",
  factType: "transaction",
  grainStatement: "one row per order line",
  grain: ["order_id", "line_no"],
  dimensions: [
    {
      uid: "d1",
      name: "Customer",
      conformed: null,
      source: "sales.customers",
      key: ["customer_id"],
      attributes: ["name", "region"],
      scd: "type2",
      validTime: "valid_from",
      recordedTime: "loaded_at",
      via: "customer_id",
    },
    {
      uid: "d2",
      name: "Product",
      conformed: null,
      source: "sales.products",
      key: ["sku"],
      attributes: ["title"],
      scd: "type1",
      validTime: "ignored",
      recordedTime: "ignored",
      via: "sku",
    },
    {
      uid: "d3",
      name: "Date",
      conformed: "dim_date",
      source: null,
      key: [],
      attributes: [],
      scd: "type1",
      validTime: null,
      recordedTime: null,
      via: "order_date",
    },
  ],
  measures: [
    { column: "amount", agg: "sum", additivity: "additive" },
    { column: "unit_price", agg: "avg", additivity: "nonAdditive" },
  ],
};

const VAULT: VaultAnswers = {
  domainId: "crm",
  hubs: [
    {
      uid: "h1",
      concept: "Customer",
      source: "crm.customers",
      businessKey: ["customer_no"],
      sameAsSource: "crm.customer_merges",
      sameAsMaster: "master_no",
      sameAsDuplicate: "duplicate_no",
    },
    {
      uid: "h2",
      concept: "Order",
      source: "shop.orders",
      businessKey: ["order_no"],
      sameAsSource: null,
      sameAsMaster: null,
      sameAsDuplicate: null,
    },
  ],
  links: [
    {
      uid: "l1",
      name: "",
      source: "shop.orders",
      hubs: ["h1", "h2"],
      via: { h1: "customer_no", h2: "order_no" },
      ends: true,
      validTime: "assigned_at",
      recordedTime: "loaded_at",
    },
  ],
  historyDepth: "full",
  satellites: [
    {
      uid: "s1",
      name: "CRM",
      parent: "h1",
      source: "crm.customers",
      parentKey: ["customer_no"],
      attributes: ["name", "email"],
      groupedBy: "sensitivity",
      multiActive: [],
      validTime: "valid_from",
      recordedTime: "loaded_at",
    },
    {
      uid: "s2",
      name: "phones",
      parent: "h1",
      source: "crm.phones",
      parentKey: ["customer_no"],
      attributes: ["number"],
      groupedBy: "source",
      multiActive: ["phone_type"],
      validTime: "valid_from",
      recordedTime: "loaded_at",
    },
  ],
  rules: [{ uid: "r1", target: "h1", text: "lifetime value = sum of order totals" }],
};

const byId = <T>(tables: unknown[], id: string) =>
  (tables as { id: string }[]).find((x) => x.id === id) as T;

describe("conventional names", () => {
  it("are the method's prefix and the user's words, lower-case and underscored", () => {
    expect(conventionalName("dim_", "Customer")).toBe("dim_customer");
    expect(conventionalName("fact_", "Order fulfillment")).toBe("fact_order_fulfillment");
    expect(conventionalName("lnk_", "Customer", "same as")).toBe("lnk_customer_same_as");
    expect(conventionalName("sat_", " Product ", "")).toBe("sat_product");
  });
});

describe("a star schema's answers", () => {
  const plan = planStar(STAR, t);

  it("build a dim_ entity per new dimension, its change handling as its history", () => {
    const customer = byId<PlannedEntity>(plan.tables, "dim:d1");
    expect(customer).toMatchObject({
      primitive: "entity",
      role: "dimension",
      name: "dim_customer",
      source: "sales.customers",
      key: ["customer_id"],
      attributes: ["name", "region"],
      history: "scd2",
      validTime: "valid_from",
      recordedTime: "loaded_at",
    });
    // Type 1 overwrites: no history, so no times.
    expect(byId<PlannedEntity>(plan.tables, "dim:d2")).toMatchObject({
      name: "dim_product",
      history: "none",
      validTime: null,
      recordedTime: null,
    });
  });

  it("build no table for a conformed dimension: the fact relates to the existing one", () => {
    expect(plan.tables.map((x) => x.id)).toEqual(["dim:d1", "dim:d2", "fact"]);
    const fact = byId<PlannedFact>(plan.tables, "fact");
    expect(fact.dimensions).toEqual([
      { target: { planned: "dim:d1" }, via: "customer_id" },
      { target: { planned: "dim:d2" }, via: "sku" },
      { target: { existing: "dim_date" }, via: "order_date" },
    ]);
  });

  it("build one fact_ fact at the grain with its measures", () => {
    expect(byId<PlannedFact>(plan.tables, "fact")).toMatchObject({
      primitive: "fact",
      name: "fact_order_fulfillment",
      source: "sales.order_lines",
      grain: ["order_id", "line_no"],
      measures: [
        { column: "amount", agg: "sum" },
        { column: "unit_price", agg: "avg" },
      ],
    });
  });

  it("describe each table by its role and the answers that made it, as a draft", () => {
    const names = { "dim:d1": "customer", "dim:d2": "dim_product", fact: "fact_order_fulfillment" };
    const fact = byId<PlannedFact>(plan.tables, "fact").describe((id) => names[id as "fact"]);
    expect(fact).toMatch(/^Draft: star schema fact of the Order fulfillment process/);
    expect(fact).toContain("Transaction");
    expect(fact).toContain("one row per order line");
    // The dimension's final name, as the user left it at review.
    expect(fact).toContain("customer, dim_product, dim_date");
    expect(fact).toContain("sum(amount), Additive");
    expect(fact).toContain("avg(unit_price), Non-additive");
    const dim = byId<PlannedEntity>(plan.tables, "dim:d1").describe((id) => id);
    expect(dim).toMatch(/^Draft: star schema dimension "Customer"/);
    expect(dim).toContain("Type 2: keep every version");
  });
});

describe("a Data Vault's answers", () => {
  const plan = planVault(VAULT, t);

  it("build a hub_ entity per hub, keyed on its business key, without history", () => {
    expect(byId<PlannedEntity>(plan.tables, "hub:h1")).toMatchObject({
      primitive: "entity",
      role: "hub",
      name: "hub_customer",
      source: "crm.customers",
      key: ["customer_no"],
      attributes: [],
      history: "none",
    });
  });

  it("build a link as a fact with no measures, its grain the keys, related to each hub", () => {
    expect(byId<PlannedFact>(plan.tables, "lnk:l1")).toMatchObject({
      primitive: "fact",
      role: "link",
      name: "lnk_customer_order",
      source: "shop.orders",
      grain: ["customer_no", "order_no"],
      measures: [],
      dimensions: [
        { target: { planned: "hub:h1" }, via: "customer_no" },
        { target: { planned: "hub:h2" }, via: "order_no" },
      ],
    });
  });

  it("build a link that ends an effectivity satellite keyed on its keys with valid time", () => {
    expect(byId<PlannedEntity>(plan.tables, "eff:l1")).toMatchObject({
      primitive: "entity",
      role: "effectivity",
      name: "sat_customer_order_effectivity",
      key: ["customer_no", "order_no"],
      history: "scd2",
      validTime: "assigned_at",
      recordedTime: "loaded_at",
    });
  });

  it("build a same-as link relating the hub to itself on both keys", () => {
    expect(byId<PlannedFact>(plan.tables, "sal:h1")).toMatchObject({
      role: "sameAs",
      name: "lnk_customer_same_as",
      source: "crm.customer_merges",
      grain: ["master_no", "duplicate_no"],
      measures: [],
      dimensions: [
        { target: { planned: "hub:h1" }, via: "master_no" },
        { target: { planned: "hub:h1" }, via: "duplicate_no" },
      ],
    });
  });

  it("build each satellite as an entity keyed on its hub's key, with SCD2 history", () => {
    expect(byId<PlannedEntity>(plan.tables, "sat:s1")).toMatchObject({
      role: "satellite",
      name: "sat_customer_crm",
      key: ["customer_no"],
      attributes: ["name", "email"],
      history: "scd2",
      validTime: "valid_from",
      recordedTime: "loaded_at",
    });
    // Multi-active: the key also tells apart the rows active at once.
    expect(byId<PlannedEntity>(plan.tables, "sat:s2")).toMatchObject({
      name: "sat_customer_phones",
      key: ["customer_no", "phone_type"],
    });
  });

  it("keep no satellite history when only current values are kept", () => {
    const current = planVault({ ...VAULT, historyDepth: "current" }, t);
    expect(byId<PlannedEntity>(current.tables, "sat:s1")).toMatchObject({
      history: "none",
      validTime: null,
      recordedTime: null,
    });
  });

  it("record a business vault rule in its table's description, and build no table for it", () => {
    const hub = byId<PlannedEntity>(plan.tables, "hub:h1").describe((id) => id);
    expect(hub).toMatch(/^Draft: Data Vault hub of the Customer concept/);
    expect(hub).toContain("Business vault rule: lifetime value = sum of order totals.");
    expect(plan.notCreated).toHaveLength(1);
    expect(plan.notCreated[0]).toContain("lifetime value = sum of order totals");
  });

  it("describe a satellite by its hub, sources and history", () => {
    const names: Record<string, string> = { "hub:h1": "hub_customer" };
    const sat = byId<PlannedEntity>(plan.tables, "sat:s2").describe((id) => names[id] ?? id);
    expect(sat).toBe(
      "Draft: Data Vault satellite of hub_customer: number from crm.phones, grouped by Source. " +
        "History: Every version. Multi-active on phone_type.",
    );
  });
});

describe("a Data Vault's satellites are related to what they describe", () => {
  const plan = planVault(VAULT, t);

  it("each satellite to its hub, on the hub's business key", () => {
    expect(byId<PlannedEntity>(plan.tables, "sat:s1").relationships).toEqual([
      {
        target: { planned: "hub:h1" },
        sourceColumns: ["customer_no"],
        targetColumns: ["customer_no"],
      },
    ]);
    // A multi-active satellite relates on the hub's key alone, not its multi-active column.
    expect(byId<PlannedEntity>(plan.tables, "sat:s2").relationships).toEqual([
      {
        target: { planned: "hub:h1" },
        sourceColumns: ["customer_no"],
        targetColumns: ["customer_no"],
      },
    ]);
  });

  it("an effectivity satellite to its link, on the link's keys", () => {
    expect(byId<PlannedEntity>(plan.tables, "eff:l1").relationships).toEqual([
      {
        target: { planned: "lnk:l1" },
        sourceColumns: ["customer_no", "order_no"],
        targetColumns: ["customer_no", "order_no"],
      },
    ]);
  });

  it("a link satellite to its link, its key columns paired with the link's in order", () => {
    const withLinkSat = planVault(
      {
        ...VAULT,
        satellites: [
          {
            uid: "s9",
            name: "status",
            parent: "l1",
            source: "shop.order_status",
            parentKey: ["cust", "ord"],
            attributes: ["status"],
            groupedBy: "rateOfChange",
            multiActive: [],
            validTime: "valid_from",
            recordedTime: "loaded_at",
          },
        ],
      },
      t,
    );
    expect(byId<PlannedEntity>(withLinkSat.tables, "sat:s9")).toMatchObject({
      role: "linkSatellite",
      relationships: [
        {
          target: { planned: "lnk:l1" },
          sourceColumns: ["cust", "ord"],
          targetColumns: ["customer_no", "order_no"],
        },
      ],
    });
  });

  it("hubs, links and dimensions carry no relationship of their own", () => {
    expect(byId<PlannedEntity>(plan.tables, "hub:h1").relationships).toEqual([]);
    expect(
      planStar(STAR, t).tables.flatMap((x) => (x.primitive === "entity" ? x.relationships : [])),
    ).toEqual([]);
  });

  it("are created after every table, by each table's virtual name, many to one", async () => {
    const names = Object.fromEntries(plan.tables.map((x) => [x.id, x.name]));
    const order: string[] = [];
    const api = {
      registerEntity: vi.fn(async (i: Record<string, unknown>) => {
        order.push(`table ${String(i.name)}`);
        return { success: true, message: "" };
      }),
      registerFact: vi.fn(async (i: Record<string, unknown>) => {
        order.push(`table ${String(i.name)}`);
        return { success: true, message: "" };
      }),
      createRelationships: vi.fn(async (inputs: Record<string, unknown>[]) => {
        order.push(...inputs.map((i) => `relationship ${String(i.id)}`));
        return inputs.map(() => ({ success: true, message: "" }));
      }),
      // Registration gave the hub an alias under the org's naming rules.
      virtualNames: vi.fn(async () => ({ hub_customer: "hubCustomer" })),
    };
    const rows = await createPlan(plan, names, api);
    const firstRel = order.findIndex((o) => o.startsWith("relationship"));
    expect(order.slice(0, firstRel).every((o) => o.startsWith("table"))).toBe(true);
    expect(order.slice(firstRel).every((o) => o.startsWith("relationship"))).toBe(true);
    // REQ-1914: every relationship in one action, built once.
    expect(api.createRelationships).toHaveBeenCalledTimes(1);
    expect(api.createRelationships.mock.calls[0][0]).toEqual([
      {
        id: "sat_customer_order_effectivity__lnk_customer_order",
        sourceTableId: "sat_customer_order_effectivity",
        targetTableId: "lnk_customer_order",
        sourceColumn: "customer_no,order_no",
        targetColumn: "customer_no,order_no",
        cardinality: "many-to-one",
      },
      {
        id: "sat_customer_crm__hubCustomer",
        sourceTableId: "sat_customer_crm",
        targetTableId: "hubCustomer",
        sourceColumn: "customer_no",
        targetColumn: "customer_no",
        cardinality: "many-to-one",
      },
      {
        id: "sat_customer_phones__hubCustomer",
        sourceTableId: "sat_customer_phones",
        targetTableId: "hubCustomer",
        sourceColumn: "customer_no",
        targetColumn: "customer_no",
        cardinality: "many-to-one",
      },
    ]);
    const rels = rows.filter((r) => r.primitive === "relationship");
    expect(rels.map((r) => [r.name, r.status, r.role])).toEqual([
      ["sat_customer_order_effectivity → lnk_customer_order", "created", "effectivity"],
      ["sat_customer_crm → hub_customer", "created", "satellite"],
      ["sat_customer_phones → hub_customer", "created", "satellite"],
    ]);
  });

  it("a refused relationship is named and the others are created", async () => {
    const names = Object.fromEntries(plan.tables.map((x) => [x.id, x.name]));
    const api = {
      registerEntity: vi.fn(async () => ({ success: true, message: "" })),
      registerFact: vi.fn(async () => ({ success: true, message: "" })),
      createRelationships: vi.fn(async () => [
        { success: true, message: "" },
        { success: false, message: "id taken" },
        { success: true, message: "" },
      ]),
      virtualNames: vi.fn(async () => ({})),
    };
    const rows = await createPlan(plan, names, api);
    expect(api.createRelationships).toHaveBeenCalledTimes(1);
    expect(
      rows.filter((r) => r.primitive === "relationship").map((r) => [r.status, r.message]),
    ).toEqual([
      ["created", undefined],
      ["failed", "id taken"],
      ["created", undefined],
    ]);
  });

  it("a hub that became a request is shown requested, and nothing relates to it yet", async () => {
    // REQ-2516: the caller may not materialize it, so there is no table to relate to.
    const names = Object.fromEntries(plan.tables.map((x) => [x.id, x.name]));
    const api = {
      registerEntity: vi.fn(async (i: Record<string, unknown>) => ({
        success: true,
        message: "",
        requested: i.name === "hub_customer",
      })),
      registerFact: vi.fn(async () => ({ success: true, message: "" })),
      createRelationships: vi.fn(async (inputs: Record<string, unknown>[]) =>
        inputs.map(() => ({ success: true, message: "" })),
      ),
      virtualNames: vi.fn(async () => ({})),
    };
    const rows = await createPlan(plan, names, api);
    expect(rows.find((r) => r.name === "hub_customer")?.status).toBe("requested");
    const related = rows.filter((r) => r.primitive === "relationship");
    const toHub = related.filter((r) => r.name.includes("hub_customer"));
    expect(toHub.length).toBeGreaterThan(0);
    expect(toHub.every((r) => r.status === "notReached")).toBe(true);
    const sent = api.createRelationships.mock.calls.flatMap(([inputs]) => inputs);
    expect(sent).toHaveLength(related.length - toHub.length);
  });

  it("a call that raises fails every relationship it carried, by its message", async () => {
    const names = Object.fromEntries(plan.tables.map((x) => [x.id, x.name]));
    const api = {
      registerEntity: vi.fn(async () => ({ success: true, message: "" })),
      registerFact: vi.fn(async () => ({ success: true, message: "" })),
      createRelationships: vi.fn(async (): Promise<{ success: boolean; message: string }[]> => {
        throw new Error("network down");
      }),
      virtualNames: vi.fn(async () => ({})),
    };
    const rows = await createPlan(plan, names, api);
    expect(
      rows.filter((r) => r.primitive === "relationship").map((r) => [r.status, r.message]),
    ).toEqual([
      ["failed", "network down"],
      ["failed", "network down"],
      ["failed", "network down"],
    ]);
  });
});

describe("creating a plan", () => {
  it("registers its entities first, then its facts, by the names kept at review", async () => {
    const plan = planStar(STAR, t);
    const calls: [string, Record<string, unknown>][] = [];
    const api = {
      registerEntity: vi.fn(async (i: Record<string, unknown>) => {
        calls.push(["entity", i]);
        return { success: true, message: "" };
      }),
      registerFact: vi.fn(async (i: Record<string, unknown>) => {
        calls.push(["fact", i]);
        return { success: true, message: "" };
      }),
      createRelationships: vi.fn(async (inputs: Record<string, unknown>[]) =>
        inputs.map(() => ({ success: true, message: "" })),
      ),
      virtualNames: vi.fn(async () => ({})),
    };
    const names = { "dim:d1": "customer", "dim:d2": "dim_product", fact: "sales" };
    const rows = await createPlan(plan, names, api);
    expect(calls.map(([k, i]) => `${k} ${String(i.name)}`)).toEqual([
      "entity customer",
      "entity dim_product",
      "fact sales",
    ]);
    expect(calls[0][1]).toMatchObject({
      source: "sales.customers",
      domainId: "sales",
      key: ["customer_id"],
      history: "scd2",
      validTime: "valid_from",
      recordedTime: "loaded_at",
    });
    expect(String(calls[0][1].description)).toMatch(/^Draft: /);
    // A type 1 dimension sends no times.
    expect(calls[1][1]).not.toHaveProperty("validTime");
    expect(calls[2][1]).toMatchObject({
      grain: ["order_id", "line_no"],
      dimensions: [
        { entity: "customer", via: "customer_id" },
        { entity: "dim_product", via: "sku" },
        { entity: "dim_date", via: "order_date" },
      ],
    });
    expect(rows.map((r) => [r.name, r.status])).toEqual([
      ["customer", "created"],
      ["dim_product", "created"],
      ["sales", "created"],
    ]);
    expect(rows[2].relatesTo).toEqual(["customer", "dim_product", "dim_date"]);
  });

  it("stops at the first refusal, leaving what was made and reporting the rest", async () => {
    const plan = planVault(VAULT, t);
    const names = Object.fromEntries(plan.tables.map((x) => [x.id, x.name]));
    const api = {
      registerEntity: vi.fn(async (i: Record<string, unknown>) =>
        i.name === "sat_customer_order_effectivity"
          ? { success: false, message: "name taken" }
          : { success: true, message: "" },
      ),
      registerFact: vi.fn(async () => ({ success: true, message: "" })),
      createRelationships: vi.fn(async (inputs: Record<string, unknown>[]) =>
        inputs.map(() => ({ success: true, message: "" })),
      ),
      virtualNames: vi.fn(async () => ({})),
    };
    const rows = await createPlan(plan, names, api);
    expect(api.registerFact).not.toHaveBeenCalled();
    // Nothing is related once a table was refused: those relationships are reported, not made.
    expect(api.createRelationships).not.toHaveBeenCalled();
    expect(rows.filter((r) => r.primitive === "relationship").map((r) => r.status)).toEqual([
      "notReached",
      "notReached",
      "notReached",
    ]);
    const status = Object.fromEntries(rows.map((r) => [r.name, r.status]));
    expect(status).toMatchObject({
      hub_customer: "created",
      hub_order: "created",
      sat_customer_order_effectivity: "failed",
      sat_customer_crm: "notReached",
      lnk_customer_order: "notReached",
    });
    expect(rows.find((r) => r.status === "failed")?.message).toBe("name taken");
  });

  it("a star schema's dimensions relate to its fact only through the fact", async () => {
    const plan = planStar(STAR, t);
    const api = {
      registerEntity: vi.fn(async () => ({ success: true, message: "" })),
      registerFact: vi.fn(async () => ({ success: true, message: "" })),
      createRelationships: vi.fn(async (inputs: Record<string, unknown>[]) =>
        inputs.map(() => ({ success: true, message: "" })),
      ),
      virtualNames: vi.fn(async () => ({})),
    };
    await createPlan(plan, Object.fromEntries(plan.tables.map((x) => [x.id, x.name])), api);
    expect(api.createRelationships).not.toHaveBeenCalled();
    expect(api.virtualNames).not.toHaveBeenCalled();
  });

  it("sends a link with no measures", () => {
    const plan = planVault(VAULT, t);
    const names = Object.fromEntries(plan.tables.map((x) => [x.id, x.name]));
    const link = plan.tables.find((x) => x.id === "lnk:l1")!;
    expect(registrationInput(link, plan, names)).toMatchObject({
      name: "lnk_customer_order",
      domainId: "crm",
      grain: ["customer_no", "order_no"],
      measures: [],
      dimensions: [
        { entity: "hub_customer", via: "customer_no" },
        { entity: "hub_order", via: "order_no" },
      ],
    });
  });
});
