// Copyright (c) 2026 Kenneth Stott
// Canary: aeb687c8-52c7-4611-9c58-5dcc965b2c55
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2459's scenario as a model: customer in a CRM, a billing and a web source; pets and vets
// joined by TREATED_BY through pet_visits; inquiries with a customer key; and the hubs and
// generated relationships the server registers for the three entities.

import type { EntityTables } from "../api/entities";
import { domainToSqlName } from "../naming";
import type { Domain, ListedColumn, ListedTable, Relationship } from "../types/admin";

export const CUSTOMER = "customer";
export const PET = "pet";
export const VET = "vet";
export const IDS = {
  customers: 1,
  accounts: 2,
  visitors: 3,
  pets: 4,
  vets: 5,
  petVisits: 6,
  inquiries: 7,
  customerHub: 101,
  petHub: 102,
  vetHub: 103,
  customerValues: 104,
  crmLinks: 105,
  storeEdges: 106,
} as const;

const column = (columnName: string, key: "primary" | "foreign" | null = null): ListedColumn =>
  ({
    columnName,
    computedSqlAlias: columnName,
    dataType: "integer",
    isPrimaryKey: key === "primary",
    isForeignKey: key === "foreign",
    description: null,
    nativeFilterType: null,
  }) as unknown as ListedColumn;

export const entityTable = (
  id: number,
  tableName: string,
  domainId: string,
  columns: ListedColumn[] = [column("id", "primary"), column("name")],
): ListedTable =>
  ({
    id,
    tableName,
    domainId,
    alias: null,
    sourceId: `${domainId}-db`,
    schemaName: "public",
    sqlSchema: domainToSqlName(domainId),
    sqlName: tableName,
    description: null,
    columns,
    viewSql: null,
    withdrawn: false,
    sourceWithdrawn: false,
  }) as unknown as ListedTable;

export const rel = (
  id: string,
  sourceTableId: number,
  targetTableId: number,
  over: Partial<Relationship> = {},
): Relationship =>
  ({
    id,
    sourceTableId,
    targetTableId,
    sourceTableName: `t${sourceTableId}`,
    targetTableName: `t${targetTableId}`,
    sourceDomainId: "store",
    sourceColumn: "a",
    targetColumn: "b",
    cardinality: "many-to-one",
    alias: null,
    graphqlAlias: null,
    computedCypherAlias: null,
    cypherType: null,
    disableCypher: false,
    relationKind: "related",
    relationKindConfirmed: true,
    needsReview: false,
    physicalName: null,
    viaTableId: null,
    viaTableName: null,
    viaSourceColumn: null,
    viaTargetColumn: null,
    viaTypeColumn: null,
    viaTypeValue: null,
    withdrawn: false,
    generated: false,
    parameters: [],
    properties: [],
    ...over,
  }) as unknown as Relationship;

export const entityDomains: Domain[] = ["crm", "billing", "web", "store", "entities"].map(
  (id) => ({ id, description: "" }) as Domain,
);

export const ENTITY_TABLES: { tables: ListedTable[]; entities: EntityTables } = {
  tables: [
    entityTable(IDS.customers, "customers", "crm"),
    entityTable(IDS.accounts, "accounts", "billing"),
    entityTable(IDS.visitors, "visitors", "web"),
    entityTable(IDS.pets, "pets", "store"),
    entityTable(IDS.vets, "vets", "store"),
    entityTable(IDS.petVisits, "pet_visits", "store", [
      column("visit_id", "primary"),
      column("pet_id", "foreign"),
      column("vet_id", "foreign"),
    ]),
    entityTable(IDS.inquiries, "inquiries", "store", [
      column("id", "primary"),
      column("customer_id", "foreign"),
    ]),
    entityTable(IDS.customerHub, "customer", "entities"),
    entityTable(IDS.petHub, "pet", "entities"),
    entityTable(IDS.vetHub, "vet", "entities"),
    entityTable(IDS.customerValues, "customer__values", "entities"),
    entityTable(IDS.crmLinks, "crm_entity_links", "crm"),
    entityTable(IDS.storeEdges, "store_entity_edges", "store"),
  ],
  entities: {
    views: [
      IDS.customerHub,
      IDS.petHub,
      IDS.vetHub,
      IDS.customerValues,
      IDS.crmLinks,
      IDS.storeEdges,
    ],
    entities: [
      {
        name: CUSTOMER,
        definition: "A person we sell to",
        hub_table_id: IDS.customerHub,
        tables: [IDS.customers, IDS.accounts, IDS.visitors],
        references: [IDS.inquiries],
      },
      {
        name: PET,
        definition: null,
        hub_table_id: IDS.petHub,
        tables: [IDS.pets],
        references: [IDS.petVisits],
      },
      {
        name: VET,
        definition: null,
        hub_table_id: IDS.vetHub,
        tables: [IDS.vets],
        references: [IDS.petVisits],
      },
    ],
  },
};

const junction = {
  viaTableId: IDS.petVisits,
  viaTableName: "pet_visits",
  viaSourceColumn: "pet_id",
  viaTargetColumn: "vet_id",
};

export const entityRelationships: Relationship[] = [
  // The hub's own, as the server generates them: each source's IS_CUSTOMER and its reverse, the
  // values table's, and the entity edges' TREATED_BY between the hubs.
  rel("entity:customer:crm", IDS.customers, IDS.customerHub, {
    generated: true,
    alias: "IS_CUSTOMER",
    cypherType: "IS_CUSTOMER",
    viaTableId: IDS.crmLinks,
    viaTableName: "entity_links",
  }),
  rel("entity-values:customer", IDS.customerValues, IDS.customerHub, {
    generated: true,
    alias: "VALUE_OF",
  }),
  rel("entity-edge:TREATED_BY:pet:vet:store", IDS.petHub, IDS.vetHub, {
    generated: true,
    alias: "TREATED_BY",
    cypherType: "TREATED_BY",
    cardinality: "one-to-many",
    viaTableId: IDS.storeEdges,
    viaTableName: "entity_edges",
  }),
  rel("pets-treated-by-vets", IDS.pets, IDS.vets, {
    alias: "TREATED_BY",
    cypherType: "TREATED_BY",
    cardinality: "many-to-many",
    ...junction,
  }),
  rel("inquiry-customer", IDS.inquiries, IDS.customers, { alias: "ASKED_BY" }),
];
