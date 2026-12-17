// Copyright (c) 2026 Kenneth Stott
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.
//
// The relations the bench registers in every product (REQ-2396), added to the schema `prisma db
// pull` wrote. The bench tables carry no foreign key constraint, so introspection finds no relation;
// PostGraphile reads the same ones from smart tags and Hasura from manual relationships. Each is a
// list field on the parent model and an object field on the child, as Prisma declares a relation,
// named by its object field: two relations between the same models (a zone's trips begun there and
// those ended there) are told apart by name. The relations are grouped by dataset (Hasura's
// metadata_tlc.json holds the tlc ones; wide is the nested comparison's many parents,
// nested_index.wide_sql): the bench database holds the datasets it was loaded with, and the
// container is told which (BENCH_DATASETS, comma-separated). A model or column a named dataset's
// relation needs that introspection did not produce is an error; so is an unknown dataset.
import { readFileSync, writeFileSync } from "node:fs";

export const DATASETS = {
  orders: [
    { parent: "orders", key: "order_id", child: "order_items", column: "order_id", many: "order_items", one: "order" },
  ],
  tlc: [
    {
      parent: "taxi_zones",
      key: "location_id",
      child: "taxi_trips",
      column: "pickup_zone_id",
      many: "taxi_trips",
      one: "pickup_zone",
    },
    {
      parent: "taxi_zones",
      key: "location_id",
      child: "taxi_trips",
      column: "dropoff_zone_id",
      many: "dropoff_trips",
      one: "dropoff_zone",
    },
  ],
  wide: [
    { parent: "bench_parents", key: "parent_id", child: "bench_children", column: "of_parent", many: "children", one: "parent" },
  ],
};

/** The relations of the comma-separated dataset names ``names``; an unknown or empty name is an error. */
export function relationsOf(names) {
  return names.split(",").flatMap((name) => {
    if (!Object.hasOwn(DATASETS, name)) {
      throw new Error(`unknown bench dataset "${name}": expected one of ${Object.keys(DATASETS).join(", ")}`);
    }
    return DATASETS[name];
  });
}

function modelBlock(schema, model) {
  const head = new RegExp(`^model ${model} \\{$`, "m").exec(schema);
  if (!head) {
    throw new Error(`prisma db pull produced no model ${model}: is the table in the bench database?`);
  }
  const end = schema.indexOf("\n}", head.index);
  return { start: head.index, end, body: schema.slice(head.index, end) };
}

/** The introspected type of ``field`` in a model block, e.g. ``BigInt`` or ``Int?``. */
function fieldType(body, model, field) {
  const line = new RegExp(`^\\s+${field}\\s+(\\S+)`, "m").exec(body);
  if (!line) {
    throw new Error(`model ${model} has no column ${field}`);
  }
  return line[1];
}

function addField(schema, model, line) {
  const block = modelBlock(schema, model);
  // Fields come before the block attributes (@@id, @@index, ...) introspection writes.
  const attrs = block.body.search(/^\s+@@/m);
  if (attrs === -1) {
    return `${schema.slice(0, block.end)}\n  ${line}${schema.slice(block.end)}`;
  }
  const at = block.start + attrs; // the start of a line
  return `${schema.slice(0, at)}  ${line}\n${schema.slice(at)}`;
}

export function relate(schema, relations) {
  let out = schema;
  for (const r of relations) {
    fieldType(modelBlock(out, r.parent).body, r.parent, r.key);
    // Prisma requires the object field to be optional exactly when its scalar column is.
    const optional = fieldType(modelBlock(out, r.child).body, r.child, r.column).endsWith("?") ? "?" : "";
    out = addField(out, r.parent, `${r.many} ${r.child}[] @relation("${r.one}")`);
    out = addField(
      out,
      r.child,
      `${r.one} ${r.parent}${optional} @relation("${r.one}", fields: [${r.column}], references: [${r.key}])`,
    );
  }
  return out;
}

if (import.meta.url === `file://${process.argv[1]}`) {
  const [path, datasets] = process.argv.slice(2);
  writeFileSync(path, relate(readFileSync(path, "utf8"), relationsOf(datasets)));
}
