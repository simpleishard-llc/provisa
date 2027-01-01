// Copyright (c) 2026 Kenneth Stott
// Canary: a3900f0b-e13c-40cd-8b89-42c82a16ef34
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useCallback } from "react";
import type { Dispatch, SetStateAction } from "react";
import type { StatementWarning } from "../../../api/admin";
import { headerWarnings, rowsCutWarning } from "../../../lib/statementWarnings";
import type { SchemaRel } from "../graph-schema-types";
import type { GNode, GEdge } from "../graph-model";
import { extractElements } from "../graph-model";
import type { PathScope } from "../dropPath";
import { neighboursQuery } from "../cypherEndpoints";

/** What an expansion adds to a frame's drawing. */
export interface Overlay {
  nodes: Map<string, GNode>;
  edges: Map<string, GEdge>;
  /** REQ-1949: a row limit cut this expansion: it draws some of the neighbours, not all. */
  cut?: StatementWarning;
}
export type OverlayMap = Map<string, Overlay>;

/** A row of ``neighboursQuery``: the node asked about, a relationship and its other end. */
type NeighbourRow = Record<string, unknown> & { n: GNode };
type Way = "children" | "parents";

interface UseOverlayNavigationParams {
  overlayData: OverlayMap;
  setOverlayData: Dispatch<SetStateAction<OverlayMap>>;
  frameNodes: Map<string, GNode>;
  /** The acting role's relationship types (/data/graph-schema): the only types a query is written
   * with, so the translator never meets one it does not register. */
  schemaRels: SchemaRel[];
  /** The labels no expansion reaches: their tables take arguments to read. */
  parameterized: ReadonlySet<string>;
  /** Where a node's children and parents may be: the selected domains (REQ-2135). */
  pathScope: PathScope;
}

async function fetchNeighbourRows(
  query: string,
): Promise<{ rows: NeighbourRow[]; cut: StatementWarning | undefined } | null> {
  const res = await fetch("/data/cypher", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ query, variables: {} }),
  });
  if (!res.ok) {
    const text = await res.text().catch(() => "");
    let err: unknown;
    try {
      err = JSON.parse(text);
    } catch {
      err = text;
    }
    console.error("show neighbors query failed (HTTP", res.status, "):", err);
    return null;
  }
  const data = await res.json();
  if (data.redirect) {
    // REQ-1224: over the large-result threshold, the neighbours were delivered to a file
    // rather than returned; none can be drawn, which is said, as a failed query is.
    console.error("show neighbors query was delivered to a file, not drawn:", data.redirect);
    return null;
  }
  return { rows: data.rows ?? [], cut: rowsCutWarning(headerWarnings(res)) };
}

export function useOverlayNavigation({
  overlayData,
  setOverlayData,
  frameNodes,
  schemaRels,
  parameterized,
  pathScope,
}: UseOverlayNavigationParams) {
  const resolveNode = useCallback(
    (nodeKey: string): GNode | undefined => {
      const inFrame = frameNodes.get(nodeKey);
      if (inFrame) return inFrame;
      for (const d of overlayData.values()) {
        const gNode = d.nodes.get(nodeKey);
        if (gNode) return gNode;
      }
      return undefined;
    },
    [frameNodes, overlayData],
  );

  /** The neighbours of ``keyOf``'s nodes, all of ``label``, under each node's key: one query, its
   * other ends labelled from the schema within the selected domains, one MATCH per label pair,
   * unioned (REQ-2135).
   *
   * A row limit bounds the whole answer, so one it cut has lost some node's neighbours: the nodes
   * are asked again as two halves, down to one node, which keeps the warning (REQ-1949). */
  const fetchOfLabel = useCallback(
    async (label: string, keyOf: Map<number, string>, way: Way): Promise<[string, Overlay][]> => {
      const ids = [...keyOf.keys()];
      const query = neighboursQuery(label, ids, way, schemaRels, parameterized, pathScope);
      if (query === null) return [];
      const ask = async (asked: number[], q: string): Promise<[string, Overlay][]> => {
        const answer = await fetchNeighbourRows(q);
        if (answer === null) return [];
        const { rows, cut } = answer;
        if (cut && asked.length > 1) {
          const middle = Math.ceil(asked.length / 2);
          const halves = await Promise.all(
            [asked.slice(0, middle), asked.slice(middle)].map((half) =>
              // The same label and scope as the query above, so there is one.
              ask(half, neighboursQuery(label, half, way, schemaRels, parameterized, pathScope)!),
            ),
          );
          return halves.flat();
        }
        const rowsOf = new Map<number, NeighbourRow[]>();
        for (const row of rows) {
          const held = rowsOf.get(row.n.id);
          if (held) held.push(row);
          else rowsOf.set(row.n.id, [row]);
        }
        return [...rowsOf].map(([id, own]) => {
          const key = keyOf.get(id);
          if (key === undefined) throw new Error(`neighbours of node ${id}, which was not asked`);
          return [key, { ...extractElements(own), ...(cut && { cut }) }];
        });
      };
      return ask(ids, query);
    },
    [schemaRels, parameterized, pathScope],
  );

  /** The neighbours of each of ``nodeKeys`` that has any: one query per label. */
  const fetchNeighbours = useCallback(
    async (nodeKeys: string[], way: Way): Promise<[string, Overlay][]> => {
      const byLabel = new Map<string, Map<number, string>>();
      for (const nodeKey of nodeKeys) {
        const gNode = resolveNode(nodeKey);
        // REQ-2168: a virtual node is the query's own, so the model has no neighbour of it to ask for.
        if (!gNode || gNode.id == null || gNode.virtual) continue;
        const held = byLabel.get(gNode.label);
        if (held) held.set(gNode.id, nodeKey);
        else byLabel.set(gNode.label, new Map([[gNode.id, nodeKey]]));
      }
      const found = await Promise.all(
        [...byLabel].map(([label, keyOf]) => fetchOfLabel(label, keyOf, way)),
      );
      return found.flat();
    },
    [resolveNode, fetchOfLabel],
  );

  /** Shows the neighbours of those of ``nodeKeys`` not showing them, all drawn at once; hides them
   * where every one is. */
  const toggle = useCallback(
    async (nodeKeys: string[], way: Way, circular: boolean) => {
      const suffix = circular ? `:${way}:circular` : `:${way}`;
      const toAdd = nodeKeys.filter((key) => !overlayData.has(`${key}${suffix}`));
      if (toAdd.length === 0) {
        setOverlayData((prev) => {
          const next = new Map(prev);
          nodeKeys.forEach((key) => next.delete(`${key}${suffix}`));
          return next;
        });
        return;
      }
      const found = await fetchNeighbours(toAdd, way);
      if (found.length === 0) return;
      setOverlayData((prev) => {
        const next = new Map(prev);
        for (const [key, overlay] of found) next.set(`${key}${suffix}`, overlay);
        return next;
      });
    },
    [overlayData, setOverlayData, fetchNeighbours],
  );

  const handleToggleChildren = useCallback(
    (nodeKey: string) => toggle([nodeKey], "children", false),
    [toggle],
  );
  const handleToggleChildrenCircular = useCallback(
    (nodeKey: string) => toggle([nodeKey], "children", true),
    [toggle],
  );
  const handleToggleChildrenBatch = useCallback(
    (nodeKeys: string[], circular = false) => toggle(nodeKeys, "children", circular),
    [toggle],
  );
  const handleToggleParents = useCallback(
    (nodeKey: string) => toggle([nodeKey], "parents", false),
    [toggle],
  );
  const handleToggleParentsCircular = useCallback(
    (nodeKey: string) => toggle([nodeKey], "parents", true),
    [toggle],
  );
  const handleToggleParentsBatch = useCallback(
    (nodeKeys: string[], circular = false) => toggle(nodeKeys, "parents", circular),
    [toggle],
  );

  return {
    handleToggleChildren,
    handleToggleChildrenCircular,
    handleToggleChildrenBatch,
    handleToggleParents,
    handleToggleParentsCircular,
    handleToggleParentsBatch,
  };
}
