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
 * a lookup feeds the referencing entity's attributes and yields none; a hierarchical or related
 * relationship (an association, before amended 2026-12-03) whose ends resolve to entities is an
 * edge under its own name and inverse (amended
 * 2026-12-02), or under the listed type it was unified as (by its score, or by a steward); a
 * proposed or declined unification links to the review, as does an own name another type holds. Read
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
  if (kind === "lookup") return t("entityGraph.relationshipEdges.lookup");
  if (edges === null) return t("entityGraph.relationshipEdges.unresolved");
  const review = (
    <EntityPageLink href="/context/entities?tab=review" testId="relationship-entity-edges-review">
      {t("entityGraph.relationshipEdges.reviewLink")}
    </EntityPageLink>
  );
  if (edges.state === "conflict")
    return (
      <>
        {t("entityGraph.relationshipEdges.conflict", { name: edges.own_name })} {review}
      </>
    );
  const ends = { from: edges.row_entity, to: edges.end_entity };
  if (edges.state === "auto" || edges.state === "accepted")
    return (
      <>
        {t(`entityGraph.relationshipEdges.${edges.state}`, ends)} <Code>{edges.edge_type}</Code>
      </>
    );
  return (
    <>
      {t("entityGraph.relationshipEdges.own", ends)} <Code>{edges.edge_type}</Code> (
      {t("entityGraph.relationshipEdges.inverse")} <Code>{edges.own_inverse}</Code>)
      {edges.state === "review" && (
        <>
          {" "}
          {t("entityGraph.relationshipEdges.proposed")} {review}
        </>
      )}
      {edges.state === "rejected" && (
        <>
          {" "}
          {t("entityGraph.relationshipEdges.rejected", { reason: edges.reason ?? "" })} {review}
        </>
      )}
    </>
  );
}
