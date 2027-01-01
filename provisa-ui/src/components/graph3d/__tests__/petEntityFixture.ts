// Copyright (c) 2026 Kenneth Stott
// Canary: 8d782816-2a45-48c7-a956-34a6b66ad438
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2459 (amended 2026-12-24): a pet entity as the demo draws it. pets feeds it (its microchip and
// name, and its breed, an attribute bound to a term of its own) and holds a mother, another pet;
// vets feeds the entity vet; visits only refers to both; clinics is reached by a plain term alone.

import type { EntitySource } from "../../../api/entities";
import type { GraphData, GraphNode } from "../graphModel";

const table = (id: number, label: string): GraphNode => ({
  id: `t:${id}`,
  type: "table",
  label,
  registered: label,
  stored: true,
  domains: ["pets"],
  info: { source: "petstore" },
});
const column = (t: number, name: string) =>
  ({ id: `c:${t}:${name}`, type: "column", label: name, parent: `t:${t}` }) as const;
const has = (t: number, name: string) =>
  ({ id: `h:${t}:${name}`, a: `t:${t}`, b: `c:${t}:${name}`, kind: "has_column" }) as const;
const is = (term: number, t: number, name: string) =>
  ({
    id: `b:${term}:${t}:${name}`,
    a: `term:${term}`,
    b: `c:${t}:${name}`,
    kind: "term_binding",
    label: "IS",
  }) as const;

export const PETS: GraphData = {
  nodes: [
    { id: "term:1", type: "term", label: "pet", entity: "resolved" },
    { id: "term:2", type: "term", label: "vet", entity: "resolved" },
    { id: "term:3", type: "term", label: "breed" },
    // Given first, so an order that only kept them would draw them first.
    table(30, "clinics"),
    table(20, "visits"),
    table(10, "pets"),
    table(11, "vets"),
    column(30, "breed_seen"),
    column(20, "pet_id"),
    column(20, "vet_id"),
    column(20, "notes"),
    column(10, "microchip"),
    column(10, "name"),
    column(10, "breed"),
    column(10, "mother_id"),
    column(11, "license"),
  ],
  edges: [
    { id: "e1", a: "term:3", b: "term:1", kind: "term_edge", label: "PART_OF" },
    is(1, 20, "pet_id"),
    is(1, 10, "microchip"),
    is(1, 10, "name"),
    is(1, 10, "mother_id"),
    is(2, 20, "vet_id"),
    is(2, 11, "license"),
    is(3, 10, "breed"),
    is(3, 30, "breed_seen"),
    has(30, "breed_seen"),
    has(20, "pet_id"),
    has(20, "vet_id"),
    has(20, "notes"),
    has(10, "microchip"),
    has(10, "name"),
    has(10, "breed"),
    has(10, "mother_id"),
    has(11, "license"),
  ],
};

/** The same with the product that holds pets, here a view, and visits, by the Product map's rules. */
export const PET_PRODUCT: GraphData = {
  nodes: [
    ...PETS.nodes.map((n) => (n.id === "t:10" ? { ...n, view: "pet_store.pets" } : n)),
    { id: "p:9", type: "product", label: "Pet care", domains: ["pets"] },
  ],
  edges: [
    ...PETS.edges,
    { id: "m:10", a: "p:9", b: "t:10", kind: "member" },
    { id: "m:20", a: "p:9", b: "t:20", kind: "member" },
  ],
};

const source = (
  table_id: number,
  column_name: string,
  term_id: number,
  role: EntitySource["role"],
): EntitySource => ({
  domain_id: "pets",
  table_id,
  table_name: `stored_${table_id}`,
  column_name,
  term_id,
  role,
  key_space: null,
  survivorship: null,
  separator: null,
});

/** The entities as the server lists them, with their confirmed sources. */
export const ENTITIES = [
  {
    term_id: 1,
    sources: [
      source(10, "microchip", 1, "identifier"),
      source(10, "name", 1, "name"),
      source(10, "breed", 3, "attribute"),
    ],
    hidden_sources: 0,
  },
  { term_id: 2, sources: [source(11, "license", 2, "identifier")], hidden_sources: 0 },
];
