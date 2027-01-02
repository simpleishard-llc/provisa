// Copyright (c) 2026 Kenneth Stott
// Canary: 41c0d7be-9a35-4f82-b6d1-58e27c93af04
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-25): the query opened from a source table's relationship to its
// entity's hub or golden record names its columns: the source row's, how it matched, the golden
// values as golden_COLUMN, the hub row's dates and state, no two under one name.

import { describe, expect, it } from "vitest";
import { RoleSchema, type GraphqlType, type MetaReader } from "../../../api/metaGraph";
import type { Relationship } from "../../../types/admin";
import {
  relationshipCypher,
  relationshipQueryLinks,
  relationshipQueryRef,
  type GraphSchemaDoc,
  type RelationshipQueryListed,
} from "../relationshipQueries";
import { placedBy } from "./relationshipQueryFixtures";

const listed = (
  id: number,
  domainId: string,
  tableName: string,
  alias: string | null,
  columns: string[],
): RelationshipQueryListed => ({
  id,
  domainId,
  tableName,
  alias,
  columns: columns.map((computedSqlAlias) => ({ computedSqlAlias })),
});

const USERS = listed(1, "shop", "users", null, ["id", "name", "email"]);
const HUB = listed(2, "entities", "entity_hub__customer", "customer", [
  "hub_key",
  "display_name",
  "first_seen",
  "last_seen",
  "retired",
]);
const GOLDEN = listed(3, "entities", "entity_golden__customer", "customer__golden", [
  "hub_key",
  "display_name",
  "aliases",
  "email",
]);
const LINKS = listed(4, "shop", "entity_link__shop", "shop_entity_links", [
  "source_ref",
  "raw_value",
  "hub_key",
  "rung",
  "match",
  "score",
  "seen_at",
]);
const ADOPTED = listed(5, "sales", "golden_customer", null, ["hub_key", "display_name", "email"]);

const ROOTS: Record<number, [string, string, string]> = {
  1: ["shop.users", "shop__users", "ShopUsers"],
  2: ["entities.entity_hub__customer", "entities__customer", "EntitiesCustomer"],
  3: ["entities.entity_golden__customer", "entities__customerGolden", "EntitiesCustomerGolden"],
  4: ["shop.entity_link__shop", "shop__shopEntityLinks", "ShopEntityLinks"],
  5: ["sales.golden_customer", "sales__goldenCustomer", "SalesGoldenCustomer"],
  6: ["sales.users", "sales__users", "SalesUsers"],
};

/** The schema of a role served ``tables``. */
function readerOf(tables: RelationshipQueryListed[]): MetaReader {
  const scalar: GraphqlType = { kind: "SCALAR", name: "String" };
  const list = (name: string): GraphqlType => ({
    kind: "LIST",
    name: null,
    ofType: { kind: "OBJECT", name },
  });
  return {
    schema: new RoleSchema({
      __schema: {
        queryType: { name: "Query" },
        types: [
          {
            name: "Query",
            fields: tables.map((tb) => ({ name: ROOTS[tb.id][1], type: list(ROOTS[tb.id][2]) })),
          },
          ...tables.map((tb) => ({
            name: ROOTS[tb.id][2],
            fields: tb.columns.map((c) => ({ name: c.computedSqlAlias, type: scalar })),
          })),
        ],
      },
    }),
    roots: new Map(tables.map((tb) => [ROOTS[tb.id][0], ROOTS[tb.id][1]])),
  };
}

const related = (id: string, targetTableId: number): Relationship =>
  placedBy({
    id: id as unknown as number,
    sourceTableId: 1,
    targetTableId,
    sourceColumn: "name",
    targetColumn: "hub_key",
    viaTableId: 4,
    // The name a domain's link view is known by on every graph surface, never its stored one.
    viaTableName: "entity_links",
    viaSourceColumn: "raw_value",
    viaTargetColumn: "hub_key",
    viaTypeColumn: "source_ref",
    viaTypeValue: "users.name",
  });

const TO_HUB = related("entity:customer:shop:users:1", 2);
const TO_GOLDEN = related("entity-golden:customer:entity_golden__customer:shop:users:1", 3);
const TO_ADOPTED = related("entity-golden:customer:golden_customer:shop:users:1", 5);
const EVERY = [USERS, HUB, GOLDEN, LINKS, ADOPTED];

function sqlOf(rel: Relationship, tables = EVERY): string | undefined {
  const ref = relationshipQueryRef(rel, tables);
  if (ref === null) throw new Error("no reference");
  const links = relationshipQueryLinks(
    ref,
    { reader: readerOf(tables), graph: null, vocabulary: null, odata: null },
    (tool) => tool,
  );
  return links.find((l) => l.surface === "sql")?.link.state.sql as string | undefined;
}

const FROM =
  ' from "shop"."users" as s join "shop"."shop_entity_links" as j' +
  ' on s."name" = j."raw_value" and j."source_ref" = \'users.name\'';
const HUB_JOIN = ' left join "entities"."customer" as h on j."hub_key" = h."hub_key"';

describe("Cypher of a relationship through a domain's entity link view (REQ-2252)", () => {
  // As /data/graph-schema serves them: the junction by its kind's name.
  const graph: GraphSchemaDoc = {
    node_labels: [
      { id: 1, label: "Shop:Users" },
      { id: 2, label: "Entities:Customer" },
      { id: 5, label: "Sales:GoldenCustomer" },
    ].map(({ id, label }) => ({
      label,
      table_id: id,
      pk_columns: [],
      properties: [],
      native_filter_columns: [],
    })),
    relationship_types: [
      ["IS_CUSTOMER", "Shop:Users", "Entities:Customer"],
      ["GOLDEN_CUSTOMER_HAS_USER", "Sales:GoldenCustomer", "Shop:Users"],
    ].map(([type, source, target]) => ({
      type,
      source,
      target,
      junction_table_name: "entity_links",
      join: "",
    })),
    commands: [],
  };
  const cypherOf = (rel: Relationship) => {
    const ref = relationshipQueryRef(rel, EVERY);
    if (ref === null) throw new Error("no reference");
    return relationshipCypher(ref, graph);
  };

  it("matches a source table's relationship to its hub", () => {
    expect(cypherOf({ ...TO_HUB, cypherType: "IS_CUSTOMER" })).toBe(
      "MATCH (a:Shop:Users)-[r:IS_CUSTOMER]->(b:Entities:Customer) RETURN a, r, b LIMIT 25",
    );
  });

  it("matches an adopted golden record's relationship back to its source table", () => {
    const back: Relationship = {
      ...TO_ADOPTED,
      id: "entity-golden-source:customer:golden_customer:shop:users:1" as unknown as number,
      sourceTableId: 5,
      targetTableId: 1,
      sourceColumn: "hub_key",
      targetColumn: "name",
      viaSourceColumn: "hub_key",
      viaTargetColumn: "raw_value",
      cypherType: "GOLDEN_CUSTOMER_HAS_USER",
    };
    expect(cypherOf(back)).toBe(
      "MATCH (a:Sales:GoldenCustomer)-[r:GOLDEN_CUSTOMER_HAS_USER]->(b:Shop:Users) RETURN a, r, b LIMIT 25",
    );
  });
});

describe("the query of a source table's relationship to its entity", () => {
  it.each([
    ["the hub", TO_HUB],
    ["the golden record", TO_GOLDEN],
  ])("names the source, match, golden and hub columns for %s", (_name, rel) => {
    expect(sqlOf(rel)).toBe(
      'select s."id", s."name", s."email", j."rung", j."match", j."score", j."seen_at",' +
        ' g."display_name" as "golden_display_name", g."aliases" as "golden_aliases",' +
        ' g."email" as "golden_email", h."first_seen", h."last_seen", h."retired"' +
        FROM +
        ' left join "entities"."customer__golden" as g on j."hub_key" = g."hub_key"' +
        HUB_JOIN +
        " limit 25",
    );
  });

  it("reads the adopted view for the relationship to it", () => {
    const sql = sqlOf(TO_ADOPTED);
    expect(sql).toContain('left join "sales"."golden_customer" as g');
    expect(sql).toContain('g."email" as "golden_email"');
    expect(sql).not.toContain("customer__golden");
  });

  it("gives no two columns one name, whatever the source calls its own", () => {
    const users = listed(1, "shop", "users", null, ["name", "Score", "golden_email", "retired"]);
    const sql = sqlOf(TO_GOLDEN, [users, HUB, GOLDEN, LINKS]);
    expect(sql).toContain('s."Score"');
    expect(sql).toContain('j."score" as "link_score"');
    expect(sql).toContain('g."email" as "record_golden_email"');
    expect(sql).toContain('h."retired" as "hub_retired"');
  });

  it("leaves out the hub or the golden record a role is not served", () => {
    const noHub = sqlOf(TO_GOLDEN, [USERS, GOLDEN, LINKS]);
    expect(noHub).toContain('"golden_email"');
    expect(noHub).not.toContain(" as h ");
    const noGolden = sqlOf(TO_HUB, [USERS, HUB, LINKS]);
    expect(noGolden).toContain('h."first_seen"');
    expect(noGolden).not.toContain("golden");
  });

  it("tells a table from another domain's of the same name by the domain in the id", () => {
    const others = listed(6, "sales", "users", null, ["id", "name"]);
    const ofOthers = (id: string): Relationship => ({ ...related(id, 2), sourceTableId: 6 });
    const tables = [...EVERY, others];
    expect(sqlOf(ofOthers("entity:customer:sales:users:6"), tables)).toContain("golden_email");
    expect(sqlOf(ofOthers("entity:customer:shop:users:1"), tables)).toMatch(/^select \* from/);
  });

  it("tells a table from another of its name in its domain by the table's id", () => {
    const twin = listed(6, "shop", "users", "old_users", ["id", "name"]);
    const ofTwin = (id: string, to: number): Relationship => ({
      ...related(id, to),
      sourceTableId: 6,
    });
    const tables = [...EVERY, twin];
    const golden = "entity-golden:customer:entity_golden__customer:shop:users";
    expect(sqlOf(ofTwin("entity:customer:shop:users:6", 2), tables)).toContain("golden_email");
    expect(sqlOf(ofTwin("entity:customer:shop:users:1", 2), tables)).toMatch(/^select \* from/);
    expect(sqlOf(ofTwin(`${golden}:6`, 3), tables)).toContain("first_seen");
    expect(sqlOf(ofTwin(`${golden}:1`, 3), tables)).not.toContain("first_seen");
  });

  it("is a star for a relationship no grounding generates", () => {
    expect(sqlOf(related("by-hand", 2))).toMatch(/^select \* from/);
  });
});
