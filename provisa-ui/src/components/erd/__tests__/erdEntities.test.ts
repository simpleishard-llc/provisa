// Copyright (c) 2026 Kenneth Stott
// Canary: 9c3ee51c-cedc-4db2-8d12-fa35bb89bb3f
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2459: what the ERD's Entities view draws, on the requirement's own model: customer tables in
// CRM, billing and web resolve to customer; pets and vets are entities joined by TREATED_BY through
// pet_visits; inquiries has a customer key.

import { describe, expect, it } from "vitest";
import type { EntityTables } from "../../../api/entities";
import { GRAPH_NODE_CAPS, graphNodeCount } from "../../provisa-graph/cap";
import { buildEntityElements } from "../erd-entities";
import { erdGraph } from "../erd-graph";
import { erdJson, type ErdElements } from "../erd-model";
import {
  CUSTOMER,
  ENTITY_TABLES,
  IDS,
  PET,
  VET,
  entityDomains,
  entityRelationships,
  entityTable,
  rel,
} from "../../../test-utils/erdEntityFixture";

const build = (
  over: {
    tables?: ReturnType<typeof entityTable>[];
    relationships?: ReturnType<typeof rel>[];
    entities?: EntityTables;
    expanded?: string[];
    collapsed?: string[];
    hidden?: string[];
  } = {},
): ErdElements =>
  buildEntityElements({
    tables: over.tables ?? ENTITY_TABLES.tables,
    relationships: over.relationships ?? entityRelationships,
    domains: entityDomains,
    collapsedDomains: new Set(over.collapsed ?? []),
    hiddenDomains: new Set(over.hidden ?? []),
    columnDetail: "all",
    entities: over.entities ?? ENTITY_TABLES.entities,
    expanded: new Set(over.expanded ?? []),
  });
const ids = (e: ErdElements) => e.nodes.map((n) => n.data.id).sort();
const lines = (e: ErdElements) =>
  e.edges.map(({ data: d }) => `${d.source} -[${d.label}]- ${d.target}`).sort();

describe("the ERD's Entities view", () => {
  it("draws the tables whose rows are an entity as one box, across domains", () => {
    const e = build();
    expect(ids(e)).toEqual(
      [`e:${CUSTOMER}`, `e:${PET}`, `e:${VET}`, "d:store", `t:${IDS.inquiries}`].sort(),
    );
    const box = e.nodes.find((n) => n.data.id === `e:${CUSTOMER}`)?.data;
    expect(box).toMatchObject({
      type: "entity",
      name: CUSTOMER,
      expanded: false,
      tables: ["billing.accounts", "crm.customers", "web.visitors"],
    });
  });

  it("folds a junction into its relationship's line", () => {
    const e = build();
    expect(ids(e)).not.toContain(`t:${IDS.petVisits}`);
    expect(lines(e)).toContain(`e:${PET} -[TREATED_BY]- e:${VET}`);
  });

  it("keeps a table that refers to an entity a table, linked to the box by a dashed line", () => {
    const e = build();
    const graph = erdGraph(e, ENTITY_TABLES.tables);
    const inquiries = graph.nodes.find((n) => n.id === `t:${IDS.inquiries}`);
    expect(inquiries).toMatchObject({ type: "table", standing: "reference" });
    const line = graph.edges.find((x) => x.source === inquiries?.id || x.target === inquiries?.id);
    expect([line?.source, line?.target]).toContain(`e:${CUSTOMER}`);
    expect(line?.dashed).toBe(true);
  });

  it("expands a box to its tables, each a source of it, and collapses again", () => {
    const e = build({ expanded: [CUSTOMER] });
    const graph = erdGraph(e, ENTITY_TABLES.tables);
    expect(graph.groups?.map((g) => g.id)).toContain(`e:${CUSTOMER}`);
    expect(
      graph.nodes
        .filter((n) => n.parent === `e:${CUSTOMER}`)
        .map((n) => [n.id, n.standing])
        .sort(),
    ).toEqual(
      [IDS.customers, IDS.accounts, IDS.visitors].map((id) => [`t:${id}`, "source"]).sort(),
    );
    // Its hub is the box, never a table in it, and joins none of them.
    expect(graph.nodes.map((n) => n.id)).not.toContain(`t:${IDS.customerHub}`);
    expect(lines(e).some((l) => l.includes("IS_CUSTOMER"))).toBe(false);
    // The inquiry's line now ends at the table it refers to.
    expect(lines(e)).toContain(`t:${IDS.inquiries} -[ASKED_BY]- t:${IDS.customers}`);
  });

  it("draws relationships of one name between the same two ends as one line with their count", () => {
    const more = [
      ...entityRelationships,
      rel("web-pet", IDS.visitors, IDS.pets, { alias: "OWNS" }),
      rel("crm-pet", IDS.customers, IDS.pets, { alias: "OWNS" }),
      // Read from its other side: the same relationship as crm-pet, not a third.
      rel("pet-crm", IDS.pets, IDS.customers, {
        alias: "OWNS",
        cardinality: "one-to-many",
        sourceColumn: "b",
        targetColumn: "a",
      }),
      rel("bill-pet", IDS.accounts, IDS.pets, { alias: "PAYS_FOR" }),
    ];
    const e = build({ relationships: more });
    const owns = e.edges.filter((x) => x.data.label.startsWith("OWNS"));
    expect(owns.map((x) => x.data.label)).toEqual(["OWNS ×2"]);
    expect(owns[0].data.relationshipIds).toEqual(["web-pet", "crm-pet"]);
    expect(lines(e)).toContain(`e:${CUSTOMER} -[PAYS_FOR]- e:${PET}`);
  });

  it("draws no relationship between two tables of a collapsed entity, and draws it expanded", () => {
    const relationships = [
      ...entityRelationships,
      rel("same", IDS.accounts, IDS.customers, { alias: "SAME_AS" }),
    ];
    expect(lines(build({ relationships })).join()).not.toContain("SAME_AS");
    expect(lines(build({ relationships, expanded: [CUSTOMER] }))).toContain(
      `t:${IDS.accounts} -[SAME_AS]- t:${IDS.customers}`,
    );
  });

  it("does not fold a junction that is itself an entity", () => {
    const entities: EntityTables = {
      ...ENTITY_TABLES.entities,
      entities: [
        ...ENTITY_TABLES.entities.entities,
        {
          name: "visit",
          definition: null,
          hub_table_id: null,
          tables: [IDS.petVisits],
          references: [],
        },
      ],
    };
    const e = build({ entities });
    expect(ids(e)).toContain("e:visit");
    expect(lines(e)).toContain(`e:${PET} -[TREATED_BY N:M]- e:visit`);
    expect(lines(e)).toContain(`e:visit -[TREATED_BY N:M]- e:${VET}`);
  });

  it("holds only the tables the reader has, and says nothing of another", () => {
    const tables = ENTITY_TABLES.tables.filter((t) => t.id !== IDS.accounts);
    const entities: EntityTables = {
      ...ENTITY_TABLES.entities,
      entities: ENTITY_TABLES.entities.entities.map((e) => ({
        ...e,
        tables: e.tables.filter((t) => t !== IDS.accounts),
      })),
    };
    const e = build({ tables, entities });
    const box = e.nodes.find((n) => n.data.id === `e:${CUSTOMER}`)?.data;
    expect(box).toMatchObject({ tables: ["crm.customers", "web.visitors"] });
  });

  it("counts the boxes against the node limit, not the tables in them", () => {
    const many = Array.from({ length: GRAPH_NODE_CAPS.erd + 1 }, (_, i) =>
      entityTable(1000 + i, `c${i}`, "crm"),
    );
    const entities: EntityTables = {
      views: [],
      entities: [
        {
          name: CUSTOMER,
          definition: null,
          hub_table_id: null,
          tables: many.map((t) => t.id),
          references: [],
        },
      ],
    };
    const graph = erdGraph(build({ tables: many, relationships: [], entities }), many);
    expect(graphNodeCount(graph)).toBe(1);
  });

  it("keeps a table of no entity, and a collapsed domain of them, as in Tables", () => {
    const e = build({ collapsed: ["store"] });
    expect(ids(e)).toContain("d:store");
    expect(ids(e)).not.toContain(`t:${IDS.inquiries}`);
    // The box stands though its domains are collapsed; the line ends at the domain, dashed.
    expect(lines(e)).toContain(`d:store -[ASKED_BY]- e:${CUSTOMER}`);
  });

  it("leaves out an entity all of whose tables the domain filter hides, but its hub too", () => {
    expect(ids(build({ hidden: ["store", "entities"] }))).not.toContain(`e:${PET}`);
    // The hub in a domain shown keeps the box.
    expect(ids(build({ hidden: ["store"] }))).toContain(`e:${PET}`);
  });

  it("exports the entities with their tables, and the lines' ends by name", () => {
    const json = erdJson(build());
    expect(json.entities).toContainEqual({
      name: CUSTOMER,
      description: "A person we sell to",
      expanded: false,
      tables: ["billing.accounts", "crm.customers", "web.visitors"],
    });
    expect(json.relationships).toContainEqual(
      expect.objectContaining({ source: `entity:${PET}`, target: `entity:${VET}`, count: 1 }),
    );
  });
});
