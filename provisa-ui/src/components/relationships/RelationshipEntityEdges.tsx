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
import { fetchRelationshipEdges, type EdgeReviewItem } from "../../api/entityGraph";
import { EntityPageLink } from "../EntityLink";

type Read = Awaited<ReturnType<typeof fetchRelationshipEdges>>;

/**
 * REQ-2281 (amended 2026-12-01): what a relationship yields as entity edges, on its form. Edges
 * follow from its kind (REQ-2371): an identity feeds entity resolution and yields none; an
 * association whose ends resolve to entities yields edges of its type (by rule, applied by its
 * score, or accepted), or waits in the entity relationship review, or was rejected there. Read
 * again whenever the relationship (or its kind) is, so a changed kind shows what it re-derived.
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
  edges: EdgeReviewItem | null,
) {
  if (kind === "identity") return t("entityGraph.relationshipEdges.identity");
  if (edges === null) return t("entityGraph.relationshipEdges.unresolved");
  const review = (
    <EntityPageLink href="/context/entities?tab=review" testId="relationship-entity-edges-review">
      {t("entityGraph.relationshipEdges.reviewLink")}
    </EntityPageLink>
  );
  if (edges.state === "review")
    return (
      <>
        {t("entityGraph.relationshipEdges.waiting", {
          from: edges.row_entity,
          to: edges.end_entity,
        })}{" "}
        {review}
      </>
    );
  if (edges.state === "rejected")
    return (
      <>
        {t("entityGraph.relationshipEdges.rejected", { reason: edges.reason ?? "" })} {review}
      </>
    );
  return (
    <>
      {t(`entityGraph.relationshipEdges.${edges.state}`, {
        from: edges.row_entity,
        to: edges.end_entity,
      })}{" "}
      <Code>{edges.edge_type}</Code>
    </>
  );
}
