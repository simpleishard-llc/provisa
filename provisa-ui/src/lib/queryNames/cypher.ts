// Copyright (c) 2026 Kenneth Stott
// Canary: 2818257d-f1c4-4f68-b2cb-f3b595cf7272
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { SchemaNodeLabel, SchemaRel } from "../../components/graph/graph-schema-types";
import { compoundLabelOf } from "../../components/graph/dropPath";
import { blanked, type NamedObject } from "./names";

export type CypherLabel = Pick<SchemaNodeLabel, "domainLabel" | "domainId" | "tableLabel">;
export type CypherRel = Pick<SchemaRel, "type" | "source" | "target">;

const NOT_NAMES = /\/\/[^\n]*|\/\*[\s\S]*?\*\/|'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*"/g;
const NAME = String.raw`(?:${"`"}[^${"`"}]+${"`"}|[A-Za-z_]\w*)`;
/** A node's labels (``:Ontology:Terms``) or a relationship's types (``:HAS|:IS``). */
const LABELS = new RegExp(String.raw`:\s*!?${NAME}(?:\s*(?::|\||&)\s*:?\s*!?${NAME})*`, "y");
const NAMES = new RegExp(NAME, "g");
/** The words a ``{`` after which opens a subquery, not a map. */
const SUBQUERY = /\b(?:EXISTS|COUNT|COLLECT|CALL)\s*(?:\([^()]*\)\s*)?$/i;

const spoken = (name: string): string => name.replace(/^`|`$/g, "");

/** The labels and relationship types ``cypher`` names. A label with its domain's beside it is that
 * domain's; a relationship type is of both its ends' domains where one pair of ends has it, and
 * tells no domain where several do. */
export function cypherNames(
  cypher: string,
  labels: readonly CypherLabel[],
  rels: readonly CypherRel[],
): NamedObject[] {
  const text = blanked(cypher, NOT_NAMES);
  const found: NamedObject[] = [];
  const open: string[] = [];
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (c === "(" || c === "[") open.push(c);
    else if (c === "{") open.push(SUBQUERY.test(text.slice(0, i)) ? "sub" : "{");
    else if (c === ")" || c === "]" || c === "}") open.pop();
    const within = open[open.length - 1];
    // A map's key is followed by a colon too.
    if (c !== ":" || within === "{") continue;
    LABELS.lastIndex = i;
    const m = LABELS.exec(text);
    if (m === null) continue;
    const said = [...m[0].matchAll(NAMES)].map((n) => ({
      name: spoken(n[0]),
      from: i + n.index,
      to: i + n.index + n[0].length,
    }));
    found.push(
      ...(within === "["
        ? said.flatMap((s) => typeNames(s, labels, rels))
        : nodeNames(said, labels)),
    );
    i += m[0].length - 1;
  }
  return found;
}

interface Said {
  name: string;
  from: number;
  to: number;
}

function nodeNames(said: readonly Said[], labels: readonly CypherLabel[]): NamedObject[] {
  const domainOf = new Map(
    labels.flatMap((l) => (l.domainLabel && l.domainId ? [[l.domainLabel, l.domainId]] : [])) as [
      string,
      string,
    ][],
  );
  const qualified = said.flatMap((s) => domainOf.get(s.name) ?? []);
  return said.flatMap((s) => {
    const own = domainOf.get(s.name);
    const domains =
      own !== undefined
        ? [own]
        : labels
            .filter((l) => l.tableLabel === s.name && l.domainId)
            .map((l) => l.domainId as string)
            .filter((d) => qualified.length === 0 || qualified.includes(d));
    return domains.length > 0
      ? [{ text: s.name, from: s.from, to: s.to, domains: [...new Set(domains)] }]
      : [];
  });
}

function typeNames(
  s: Said,
  labels: readonly CypherLabel[],
  rels: readonly CypherRel[],
): NamedObject[] {
  const pairs = new Map(
    rels.filter((r) => r.type === s.name).map((r) => [`${r.source}>${r.target}`, r]),
  );
  if (pairs.size !== 1) return [];
  const [rel] = pairs.values();
  const domains = labels
    .filter((l) => [rel.source, rel.target].includes(compoundLabelOf(l)) && l.domainId)
    .map((l) => l.domainId as string);
  // One name per end: the type is outside the selection when either end is.
  return [...new Set(domains)].map((d) => ({
    text: s.name,
    from: s.from,
    to: s.to,
    domains: [d],
  }));
}
