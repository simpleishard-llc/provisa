// Copyright (c) 2026 Kenneth Stott
// Canary: e6295210-1250-4f11-9aae-b87b3a08e1db
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import {
  getNamedType,
  isEnumType,
  isInputObjectType,
  isObjectType,
  parse,
  TypeInfo,
  visit,
  visitWithTypeInfo,
  type ASTNode,
  type GraphQLSchema,
} from "graphql";
import type { ModelNames } from "../../api/modelNames";
import type { NamedObject } from "./names";

/** How far a type's own fields are followed to the table it wraps: a connection's ``edges`` then
 * ``node``, an aggregate's ``nodes``, a write's ``returning``. */
const WRAPPED = 2;

/** Each type's domain, by the name the whole schema has it under: a table's, by the type its root
 * field answers with; a type wrapping one table's, that table's; an argument type only one
 * domain's fields take, that domain's. */
function typeDomains(schema: GraphQLSchema, model: ModelNames): Map<string, string> {
  const roots = schema.getQueryType()?.getFields() ?? {};
  const tables = new Map<string, string>();
  for (const r of model.rootFields)
    if (r.field in roots) tables.set(getNamedType(roots[r.field].type).name, r.domainId);

  const wrapped = (name: string, depth: number): string | undefined => {
    const own = tables.get(name);
    if (own !== undefined || depth === 0) return own;
    const type = schema.getType(name);
    if (!isObjectType(type)) return undefined;
    for (const f of Object.values(type.getFields())) {
      const inner = getNamedType(f.type);
      const domain = isObjectType(inner) ? wrapped(inner.name, depth - 1) : undefined;
      if (domain !== undefined) return domain;
    }
    return undefined;
  };

  const out = new Map(tables);
  const operations = new Set(
    [schema.getQueryType(), schema.getMutationType(), schema.getSubscriptionType()].map(
      (t) => t?.name,
    ),
  );
  const taken = new Map<string, Set<string>>();
  for (const type of Object.values(schema.getTypeMap())) {
    if (!isObjectType(type) || type.name.startsWith("__")) continue;
    if (!operations.has(type.name) && !out.has(type.name)) {
      const domain = wrapped(type.name, WRAPPED);
      if (domain !== undefined) out.set(type.name, domain);
    }
    for (const f of Object.values(type.getFields())) {
      const domain = wrapped(getNamedType(f.type).name, WRAPPED);
      if (domain === undefined) continue;
      for (const a of f.args) {
        const arg = getNamedType(a.type);
        if (isInputObjectType(arg) || isEnumType(arg))
          taken.set(arg.name, (taken.get(arg.name) ?? new Set()).add(domain));
      }
    }
  }
  for (const [arg, domains] of taken) if (domains.size === 1) out.set(arg, [...domains][0]);
  return out;
}

const indexed = new WeakMap<GraphQLSchema, { model: ModelNames; domains: Map<string, string> }>();

function domainsOf(schema: GraphQLSchema, model: ModelNames): Map<string, string> {
  const held = indexed.get(schema);
  if (held?.model === model) return held.domains;
  const domains = typeDomains(schema, model);
  indexed.set(schema, { model, domains });
  return domains;
}

/** The tables and commands ``query`` names, at any depth, by the role's whole schema (every domain,
 * whatever is selected): a field by what it answers with, a command's by the command, and a type
 * named outright (a fragment's, a variable's) by its table. A query that does not parse names
 * none. */
export function graphqlNames(
  query: string,
  schema: GraphQLSchema,
  model: ModelNames,
): NamedObject[] {
  let doc;
  try {
    doc = parse(query);
  } catch {
    // By design, not a fallback: text being typed that does not parse has no names to read, and the
    // editor marks the syntax error itself.
    return [];
  }
  const domains = domainsOf(schema, model);
  const commands = new Map(
    model.commands.flatMap((c) =>
      c.graphqlField === null ? [] : [[`${c.graphqlRoot}.${c.graphqlField}`, c.domainId]],
    ) as [string, string][],
  );
  const found: NamedObject[] = [];
  const add = (node: ASTNode, text: string, domain: string | undefined) => {
    if (domain === undefined || !node.loc) return;
    found.push({ text, from: node.loc.start, to: node.loc.end, domains: [domain] });
  };
  const info = new TypeInfo(schema);
  visit(
    doc,
    visitWithTypeInfo(info, {
      Field(node) {
        const type = info.getType();
        if (!type) return;
        const command = commands.get(`${info.getParentType()?.name}.${node.name.value}`);
        const named = getNamedType(type);
        add(
          node.name,
          node.name.value,
          command ?? (isObjectType(named) ? domains.get(named.name) : undefined),
        );
      },
      NamedType(node) {
        add(node, node.name.value, domains.get(node.name.value));
      },
    }),
  );
  return found;
}
