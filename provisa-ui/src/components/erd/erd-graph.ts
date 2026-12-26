// Copyright (c) 2026 Kenneth Stott
// Canary: 1c7a3e9d-4b82-4f65-a0c3-9d6e2b8f5a17
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2239: the ERD as the one graph draws it -- its domains the groups, its tables the nodes (a
// table or a view; a junction, REQ-1588), its relationships the lines. What each is, not how it
// looks: that is ProvisaGraph's.

import type { ListedTable } from "../../types/admin";
import type { GraphSpec } from "../provisa-graph/model";
import {
  columnLine,
  type ErdElements,
  type ErdNodeDomain,
  type ErdNodeEntity,
  type ErdNodeTable,
} from "./erd-model";

/** The arrowheads of a relationship's line: at the "many" end, and at both ends of one read from
 * both sides. */
function arrowOf(cardinality: string, bidirectional: boolean): "target" | "both" {
  return bidirectional || cardinality === "many-to-many" || cardinality === "many-to-one"
    ? "both"
    : "target";
}

/** The class erd-model tags a declared junction table with (REQ-1588). */
const JUNCTION_TAG = "erd-junction";

export function erdGraph(elements: ErdElements, tables: ListedTable[]): GraphSpec {
  const views = new Set(tables.filter((t) => Boolean(t.viewSql)).map((t) => t.id));
  const data = elements.nodes.map((n) => n.data);
  const entities = data.filter((d): d is ErdNodeEntity => d.type === "entity");
  return {
    groups: [
      ...data
        .filter((d): d is ErdNodeDomain => d.type === "domain")
        .map((d) => ({
          id: d.id,
          label: d.label,
          description: d.description,
          hue: d.domainId,
          data: { domainId: d.domainId },
        })),
      // REQ-2459: an expanded entity is the group its tables are drawn in.
      ...entities
        .filter((e) => e.expanded)
        .map((e) => ({
          id: e.id,
          label: e.name,
          description: e.description,
          type: "entity" as const,
          data: { entity: e.name },
        })),
    ],
    nodes: [
      // A collapsed one is one node, which the node limit counts as one (REQ-2368); its body its
      // tables, at the detail the columns of a table are drawn at.
      ...entities
        .filter((e) => !e.expanded)
        .map((e) => ({
          id: e.id,
          type: "entity" as const,
          name: e.name,
          description: e.description,
          lines: e.tables.map((name) => ({ text: name, key: true })),
          data: { entity: e.name, tableIds: e.tableIds },
        })),
      ...elements.nodes
        .filter((n): n is { data: ErdNodeTable; classes: string } => n.data.type === "table")
        .map(({ data: d, classes }) => {
          // The model's erd-junction tag makes the node a junction, which the graph draws as a
          // diamond (REQ-2239, A JUNCTION IS A DIAMOND).
          const junction = classes.split(" ").includes(JUNCTION_TAG);
          return {
            id: d.id,
            type: junction
              ? ("junction" as const)
              : views.has(d.tableId)
                ? ("view" as const)
                : ("table" as const),
            name: d.tableName,
            parent: d.parent,
            description: d.description,
            lines: junction
              ? []
              : d.columns.map((c) => ({
                  text: columnLine(c),
                  key: c.isPrimaryKey || c.isForeignKey,
                })),
            ...(d.withdrawn ? { withdrawn: true } : {}),
            ...(d.standing !== undefined ? { standing: d.standing } : {}),
            data: { tableId: d.tableId, tableName: d.tableName, domainId: d.domainId },
          };
        }),
    ],
    edges: elements.edges.map(({ data: e }) => ({
      id: e.id,
      source: e.source,
      target: e.target,
      label: e.label,
      arrow: arrowOf(e.cardinality, e.bidirectional),
      // A line to a collapsed group, or of a withdrawn relationship (REQ-1921). Every line,
      // a junction's legs included, is drawn in the shared edge colour (REQ-2239).
      // REQ-2459: nor is the line of a table that only refers to an entity solid.
      dashed: e.proxy || e.withdrawn || e.refers === true,
      data: {
        relationshipId: e.relationshipId,
        inverseId: e.inverseId,
        ...(e.relationshipIds === undefined ? {} : { relationshipIds: e.relationshipIds }),
      },
    })),
  };
}
