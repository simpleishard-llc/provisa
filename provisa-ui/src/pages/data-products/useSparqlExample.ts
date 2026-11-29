// Copyright (c) 2026 Kenneth Stott
// Canary: 9d2f6a18-c07e-4b35-8e41-1f7ba3c6d092
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2158: a table's example on the SPARQL page: the query its class's pill runs there. The class
// is the role's own: the vocabulary's table class whose labels name the table's node key
// (tableQueries tableClassOf). A table with no class, or one read by arguments, has no example.

import { useEffect, useState } from "react";
import type { MetaReader } from "../../api/metaGraph";
import { pillQuery, type SparqlVocabulary } from "../../components/graph/sparql";
import type { RelationshipQueryTable } from "../../components/relationships/relationshipQueries";
import { tableClassOf } from "../../components/relationships/tableQueries";
import type { ExampleLink } from "./tableExamples";

/** The role's vocabulary an example is read from; a refusal leaves the table with no example. */
async function readVocabulary(role: string): Promise<SparqlVocabulary> {
  const resp = await fetch("/data/sparql/vocabulary", { headers: { "X-Provisa-Role": role } });
  if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
  return (await resp.json()) as SparqlVocabulary;
}

export function sparqlQueryOf(
  table: RelationshipQueryTable,
  reader: MetaReader,
  vocabulary: SparqlVocabulary,
): string | null {
  const own = tableClassOf(table, reader, vocabulary);
  const cls = own && vocabulary.classes.find((c) => c.iri === own.iri);
  return cls && !cls.parameterized ? pillQuery({ kind: "class", iri: cls.iri }, vocabulary) : null;
}

/** The SPARQL example of ``table`` for ``role``, whose schema ``reader`` holds; null until read,
 * and while not ``wanted``. */
export function useSparqlExample(
  table: RelationshipQueryTable,
  reader: MetaReader | null,
  role: string | null,
  wanted: boolean,
): ExampleLink | null {
  const [query, setQuery] = useState<string | null>(null);
  const { id, domainId, tableName, alias } = table;
  useEffect(() => {
    if (!wanted || !role || !reader) return;
    let cancelled = false;
    readVocabulary(role).then(
      (vocabulary) =>
        !cancelled &&
        setQuery(sparqlQueryOf({ id, domainId, tableName, alias }, reader, vocabulary)),
      () => !cancelled && setQuery(null),
    );
    return () => {
      cancelled = true;
    };
  }, [id, domainId, tableName, alias, reader, role, wanted]);
  return wanted && query ? { to: "/sparql", state: { query } } : null;
}
