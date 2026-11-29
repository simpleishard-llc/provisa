// Copyright (c) 2026 Kenneth Stott
// Canary: 2e7c9a15-48b3-4d6f-9c21-a6f0e3b8d472
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2252: what the acting role is served, read once per role until the model changes: its GraphQL
// schema and root fields, its graph schema, its SPARQL vocabulary, and its OData $metadata (amended
// 2026-11-29). Each is read on its own; a
// refusal leaves that one unread, and the surfaces it names no link. A table registered, edited or
// deleted (REQ-2252, amended 2026-11-22) changes them: every read is forgotten and read again, so
// a table's links appear as soon as it is registered, without a reload.

import { useEffect, useState, useSyncExternalStore } from "react";
import { metaReader, onServedSchemasChanged, servedSchemasVersion } from "../../api/metaGraph";
import type { SparqlVocabulary } from "../graph/sparql";
import { fetchODataMetadata } from "../../api/odata";
import { parseMetadata, type ODataEntitySet } from "../../pages/odata/metadata";
import type { GraphSchemaDoc, RelationshipSurfaces } from "./relationshipQueries";

async function read<T>(url: string, role: string): Promise<T> {
  const resp = await fetch(url, { headers: { "X-Provisa-Role": role } });
  if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
  return (await resp.json()) as T;
}

const graphs = new Map<string, Promise<GraphSchemaDoc>>();
const vocabularies = new Map<string, Promise<SparqlVocabulary>>();
const odataModels = new Map<string, Promise<ODataEntitySet[]>>();
// Registered at load, so it runs before any reader is told the schemas changed.
onServedSchemasChanged(() => {
  graphs.clear();
  vocabularies.clear();
  odataModels.clear();
});

function once<T>(cache: Map<string, Promise<T>>, role: string, load: () => Promise<T>): Promise<T> {
  let p = cache.get(role);
  if (!p) {
    p = load();
    p.catch(() => cache.delete(role));
    cache.set(role, p);
  }
  return p;
}

const NONE: RelationshipSurfaces = { reader: null, graph: null, vocabulary: null, odata: null };

/** ``role``'s surfaces; each null until read, and while refused. */
export function useRelationshipSurfaces(role: string | null): RelationshipSurfaces {
  const [surfaces, setSurfaces] = useState<{ role: string; value: RelationshipSurfaces } | null>(
    null,
  );
  const version = useSyncExternalStore(onServedSchemasChanged, servedSchemasVersion);
  useEffect(() => {
    if (!role) return;
    let cancelled = false;
    const set = (part: Partial<RelationshipSurfaces>) =>
      !cancelled &&
      setSurfaces((prev) => ({
        role,
        value: { ...(prev?.role === role ? prev.value : NONE), ...part },
      }));
    const refused = () => undefined;
    metaReader(role).then((reader) => set({ reader }), refused);
    once(graphs, role, () => read<GraphSchemaDoc>("/data/graph-schema", role)).then(
      (graph) => set({ graph }),
      refused,
    );
    once(vocabularies, role, () => read<SparqlVocabulary>("/data/sparql/vocabulary", role)).then(
      (vocabulary) => set({ vocabulary }),
      refused,
    );
    once(odataModels, role, async () => parseMetadata(await fetchODataMetadata(role))).then(
      (odata) => set({ odata }),
      refused,
    );
    return () => {
      cancelled = true;
    };
  }, [role, version]);
  return role && surfaces?.role === role ? surfaces.value : NONE;
}
