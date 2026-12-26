// Copyright (c) 2026 Kenneth Stott
// Canary: 0267c7d6-eeb7-4ef6-944a-a101b9a9ed2a
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2174, REQ-2425: the graphs that open expanded -- a term's, a product's, the Product map -- each
// as its dialog (OntologyModal) takes it, the same from its own button as from a favorite.

import type { GraphDiagramId } from "../../api/favorites";
import {
  ONTOLOGY_SETTINGS,
  PRODUCT_MAP_SETTINGS,
  type GraphKey,
} from "../../pages/tables/profile3d/graphSettings";
import type { LayerId } from "./graphModel";
import {
  PRODUCT_GRAPH_LAYERS,
  PRODUCT_MAP,
  PRODUCT_MAP_LAYERS,
  WHOLE,
  productGraph,
  productPreset,
  snippetLayers,
  termGraph,
  termPreset,
  type OntologyPreset,
  type SnippetPreset,
} from "./ontologyPresets";

export interface ExpandedGraph {
  preset: OntologyPreset;
  /** The term or product it is of, on which alone it opens; none for the Product map. */
  home?: SnippetPreset;
  within?: ReadonlySet<string> | null;
  layers: LayerId[];
  settingsKey: GraphKey;
}

/** A term's or a product's graph expanded: its focus alone at a product graph's depth, the rest on
 * asking -- a term's, the rest of the ontology, bounded by the navbar's domains ``within``; a
 * product's, the Product map. */
export const expandedGraph = (
  preset: SnippetPreset,
  within: ReadonlySet<string> | null,
): ExpandedGraph =>
  preset.products
    ? {
        preset: PRODUCT_MAP,
        home: productGraph(preset),
        layers: PRODUCT_GRAPH_LAYERS,
        settingsKey: { kind: "product-graph", subject: preset.focus },
      }
    : {
        preset: WHOLE,
        home: termGraph(preset),
        within,
        layers: snippetLayers(preset),
        settingsKey: { kind: "term-graph", subject: preset.focus },
      };

export const PRODUCT_MAP_GRAPH: ExpandedGraph = {
  preset: PRODUCT_MAP,
  layers: PRODUCT_MAP_LAYERS,
  settingsKey: PRODUCT_MAP_SETTINGS,
};

/** The graph a favorite names, expanded; null for the Ontology page's own, drawn in the page. */
export function favoriteGraph(
  id: GraphDiagramId,
  within: ReadonlySet<string> | null,
): ExpandedGraph | null {
  if (id === "ontology") return null;
  if (id === "product-map") return PRODUCT_MAP_GRAPH;
  const subject = id.slice(id.indexOf(":") + 1);
  return expandedGraph(
    id.startsWith("term:") ? termPreset(Number(subject)) : productPreset(subject),
    within,
  );
}

/** What a favorite names the graph kept under ``key`` by: its term or product, else its kind. */
export function graphDiagramId(key: GraphKey): GraphDiagramId {
  if (key.subject !== null) return key.subject as GraphDiagramId;
  if (key.kind === ONTOLOGY_SETTINGS.kind || key.kind === PRODUCT_MAP_SETTINGS.kind)
    return key.kind as GraphDiagramId;
  throw new Error(`no favorite names a ${key.kind} graph`);
}
