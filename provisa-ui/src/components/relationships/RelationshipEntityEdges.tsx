// Copyright (c) 2026 Kenneth Stott
// Canary: 2f6c9a18-4e75-4b03-8d2a-e1b74c5f0a69
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Code, Text } from "@mantine/core";
import { fetchRelationshipEdges, type RelationshipEdges } from "../../api/entityGraph";

type Read = Awaited<ReturnType<typeof fetchRelationshipEdges>>;

/**
 * REQ-2281 (amended 2026-12-01): what a relationship yields as entity edges, on its form. Rules 2
 * and 3 (amended 2026-12-03): an identity feeds entity resolution and yields none; a lookup feeds
 * the referencing entity's attributes and yields none; a hierarchical or related relationship
 * whose ends resolve to entities states edges under each confirmed term edge of the type its kind
 * gives (PART_OF, RELATED_TO), served under its alias or type, and none until a steward confirms
 * one. Read again whenever the relationship (or its kind) is, so a changed kind shows what it
 * re-derived.
 */
export function RelationshipEntityEdges({ id, kind }: { id: string; kind?: string }) {
  const { t } = useTranslation();
  const [read, setRead] = useState<Read | null>(null);
  const [problem, setProblem] = useState("");
  useEffect(() => {
    fetchRelationshipEdges(id)
      .then((r) => {
        setProblem("");
        setRead(r);
      })
      .catch((e) => setProblem(String(e)));
  }, [id, kind]);
  if (problem)
    return (
      <Text fz="sm" c="red" data-testid="relationship-entity-edges-problem">
        {problem}
      </Text>
    );
  if (read === null) return null;
  return (
    <Text fz="sm" data-testid="relationship-entity-edges">
      {describe(t, read.relation_kind, read.edges)}
    </Text>
  );
}

function describe(
  t: ReturnType<typeof useTranslation>["t"],
  kind: Read["relation_kind"],
  edges: RelationshipEdges | null,
) {
  if (kind === "identity") return t("entityGraph.relationshipEdges.identity");
  if (kind === "lookup") return t("entityGraph.relationshipEdges.lookup");
  if (edges === null) return t("entityGraph.relationshipEdges.unresolved");
  if (edges.state === "unconfirmed")
    return t("entityGraph.relationshipEdges.unconfirmed", {
      from: edges.row_entity,
      to: edges.end_entity,
      type: edges.term_edge_type,
    });
  return (
    <>
      {edges.edges.map((e) => (
        <span key={`${e.edge_type}:${e.from_entity}:${e.to_entity}`}>
          {t("entityGraph.relationshipEdges.confirmed", { from: e.from_entity, to: e.to_entity })}{" "}
          <Code>{e.edge_type}</Code>{" "}
        </span>
      ))}
    </>
  );
}
