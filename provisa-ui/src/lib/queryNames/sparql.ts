// Copyright (c) 2026 Kenneth Stott
// Canary: cd5e39cc-8d6f-47da-991e-99759990df2b
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { queryPrefixes, type SparqlVocabulary } from "../../components/graph/sparql";
import { compoundLabelOf } from "../../components/graph/dropPath";
import type { CypherLabel } from "./cypher";
import { blanked, type NamedObject } from "./names";

/** String literals, then comments: a ``#`` inside an IRI starts none. */
const NOT_NAMES =
  /<[^<>\s]*>|"""[\s\S]*?"""|'''[\s\S]*?'''|"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'|#[^\n]*/g;
const DECLARED = /\b(?:PREFIX\s+[\w-]*:|BASE)\s*<[^>]*>/gi;
const TERM = /<([^<>\s]*)>|([A-Za-z_][\w-]*)?:((?:[\w:%-]|\.(?=[\w:%-]))+)/g;

/** The classes, properties, relationships and glossary terms ``sparql`` names, by the vocabulary
 * the server gives the role: a table's class and its columns' predicates are of the table's domain,
 * a relationship of both its ends', and a term of the term's. ``prefixes`` are those a query is
 * completed with when it does not declare them. */
export function sparqlNames(
  sparql: string,
  vocabulary: Pick<SparqlVocabulary, "classes" | "predicates" | "edges" | "concepts">,
  prefixes: Readonly<Record<string, string>>,
  labels: readonly CypherLabel[],
): NamedObject[] {
  const domainOf = new Map(labels.map((l) => [compoundLabelOf(l), l.domainId]));
  const ofLabels = (said: readonly string[]) => [
    ...new Set(said.flatMap((l) => domainOf.get(l) ?? [])),
  ];
  // Each IRI's domains, one list per object it names.
  const known = new Map<string, readonly string[][]>();
  for (const c of vocabulary.classes)
    known.set(c.iri, [c.kind === "term" ? (c.domains ?? []) : ofLabels(c.labels)]);
  for (const p of vocabulary.predicates)
    known.set(p.iri, [p.kind === "term" ? (p.domains ?? []) : ofLabels(p.label ? [p.label] : [])]);
  for (const c of vocabulary.concepts) known.set(c.iri, [c.domains]);
  const ends = new Map<string, Set<string>>();
  for (const e of vocabulary.edges)
    ends.set(e.iri, (ends.get(e.iri) ?? new Set()).add(`${e.source}\n${e.target}`));
  // As in Cypher, a type several pairs of ends have tells no domain.
  for (const [iri, pairs] of ends)
    if (pairs.size === 1)
      known.set(
        iri,
        [...pairs][0].split("\n").map((label) => ofLabels([label])),
      );

  const text = blanked(
    sparql.replace(NOT_NAMES, (m) => (m.startsWith("<") ? m : m.replace(/[^\n]/g, " "))),
    DECLARED,
  );
  const inUse = { ...prefixes, ...queryPrefixes(sparql) };
  return [...text.matchAll(TERM)].flatMap((m) => {
    const ns = inUse[m[2] ?? ""];
    const iri = m[1] ?? (ns === undefined ? null : ns + m[3]);
    const objects = iri === null ? undefined : known.get(iri);
    return (objects ?? [])
      .filter((domains) => domains.length > 0)
      .map((domains) => ({ text: m[0], from: m.index, to: m.index + m[0].length, domains }));
  });
}
