// Copyright (c) 2026 Kenneth Stott
// Canary: cc9b23ec-664f-482c-8871-8ddb75846b79
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { blanked, type NamedObject } from "./names";

/** A relation a SQL statement may name: its schema (a domain's SQL name, or ``metrics``), its names
 * there, and its domains. */
export interface SqlRelation {
  schema: string;
  names: readonly string[];
  domains: readonly string[];
}

/** Comments, string literals (E'' ones included) and dollar-quoted bodies: they name nothing. */
const NOT_NAMES = /--[^\n]*|\/\*[\s\S]*?\*\/|'(?:[^']|'')*'|\$(\w*)\$[\s\S]*?\$\1\$/g;
const PART = String.raw`(?:"(?:[^"]|"")+"|[A-Za-z_][\w$]*)`;
const CHAIN = new RegExp(String.raw`${PART}(?:\s*\.\s*${PART})*`, "g");
const PARTS = new RegExp(PART, "g");

const spoken = (part: string): string =>
  (part.startsWith('"') ? part.slice(1, -1).replace(/""/g, '"') : part).toLowerCase();

/** The relations ``sql`` names: ``schema.name`` wherever it stands, and a bare name read from
 * (FROM, JOIN) that no WITH of the statement defines. Names are compared without case, as the
 * server reads them. */
export function sqlNames(sql: string, relations: readonly SqlRelation[]): NamedObject[] {
  const text = blanked(sql, NOT_NAMES);
  const defined = new Set(
    [
      ...text.matchAll(
        new RegExp(
          String.raw`(${PART})\s*(?:\([^()]*\)\s*)?\bAS\s+(?:NOT\s+)?(?:MATERIALIZED\s*)?\(`,
          "gi",
        ),
      ),
    ].map((m) => spoken(m[1])),
  );
  const found: NamedObject[] = [];
  let before = "";
  for (const m of text.matchAll(CHAIN)) {
    const parts = [...m[0].matchAll(PARTS)];
    const [first, second] = parts.map((p) => spoken(p[0]));
    const read = before === "from" || before === "join";
    before = m[0].toLowerCase();
    const domains = new Set<string>();
    let end = m[0].length;
    if (second !== undefined) {
      end = parts[1].index + parts[1][0].length;
      for (const r of relations)
        if (r.schema.toLowerCase() === first && r.names.some((n) => n.toLowerCase() === second))
          r.domains.forEach((d) => domains.add(d));
    } else if (read && !defined.has(first)) {
      for (const r of relations)
        if (r.names.some((n) => n.toLowerCase() === first))
          r.domains.forEach((d) => domains.add(d));
    }
    if (domains.size > 0)
      found.push({
        text: sql.slice(m.index, m.index + end),
        from: m.index,
        to: m.index + end,
        domains: [...domains],
      });
  }
  return found;
}
