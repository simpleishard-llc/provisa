// Copyright (c) 2026 Kenneth Stott
// Canary: 456c8666-d672-42a0-828a-fc8ebf655011
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2136 (amended 2026-11-28): the graph a page's link names (?graph=), in its dialog -- a term's, a
// product's or the Product map -- opened whatever the page's list shows. The button that expands a
// graph only names it here. The Ontology page's own graph, expanded, is the page's (OntologyView).

import { useState } from "react";
import { useTranslation } from "react-i18next";
import { useViewDomains } from "../../lib/viewDomains";
import { usePageParams } from "../list/useDetailParam";
import { LinkRefused } from "./LinkRefused";
import { OntologyModal } from "./OntologyGraph";
import { favoriteGraph, type ExpandedGraph } from "./expandedGraph";
import { GRAPH_PARAM, clearGraphState, graphIdOf } from "./graphLink";

export function LinkedGraph({
  ontologyPage,
}: {
  /** The page draws the whole ontology: the Ontology page. */
  ontologyPage: boolean;
}) {
  const { params } = usePageParams();
  const within = useViewDomains();
  const named = params.get(GRAPH_PARAM);
  if (named === null) return null;
  const id = graphIdOf(named);
  const graph = id === null ? null : favoriteGraph(id, within);
  if (graph !== null) return <GraphDialog key={id} graph={graph} />;
  return id === "ontology" && ontologyPage ? null : (
    <LinkRefused refused={[{ param: GRAPH_PARAM, value: named }]} testId="graph" />
  );
}

function GraphDialog({ graph }: { graph: ExpandedGraph }) {
  const { t } = useTranslation();
  const { write } = usePageParams();
  const [name, setName] = useState<string | null>(null);
  const title =
    graph.home === undefined
      ? t("graph3d.productMap")
      : name === null
        ? t("graph3d.panelTitle")
        : t("graph3d.expandTitle", { product: name });
  return (
    <OntologyModal
      opened
      onClose={() =>
        write((p) => {
          p.delete(GRAPH_PARAM);
          clearGraphState(p);
        })
      }
      title={title}
      selected={graph.home?.focus ?? null}
      onNamed={setName}
      {...graph}
    />
  );
}
