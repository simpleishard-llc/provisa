// Copyright (c) 2026 Kenneth Stott
// Canary: 0efa1638-e55e-4519-97ce-33d1eac6ecae
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1319: a metric's Query it line, the one tables and commands draw (QuerySurfaceRow), one link
// per surface the metric is served on to the acting role (metricQueries.ts). Choosing one opens
// that Explore tab with the metric's grand total filled in and run, asking nothing (amended
// 2026-12-04).

import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router-dom";
import { QuerySurfaceRow } from "../../components/relationships/RelationshipQueryLinks";
import { useRelationshipSurfaces } from "../../components/relationships/useRelationshipSurfaces";
import { servedCommand } from "../../components/commands/commandQueries";
import { QUERY_METRIC, metricQueryLink, metricSurfaces, type MetricSurface } from "./metricQueries";

export function MetricQueryLinks({
  metric,
  actingRole,
}: {
  metric: string;
  /** The role Explore runs as: every metric the list shows is one it reads. */
  actingRole: string | null;
}) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { reader, graph } = useRelationshipSurfaces(actingRole);
  if (!actingRole) return null;
  const served = graph ? servedCommand(graph.commands, QUERY_METRIC) : null;
  const surfaces = metricSurfaces(served, reader);
  const open = (surface: MetricSurface) => {
    const link = metricQueryLink(surface, metric, served, reader, (tool, args) =>
      t("commandQuery.mcpAsk", { tool, args }),
    );
    navigate(link.to, { state: link.state });
  };
  return (
    <QuerySurfaceRow
      surfaces={surfaces}
      onChoose={open}
      labelOf={(surface) =>
        t("metricsPage.queryLink", {
          name: metric,
          surface: t(`relationshipRow.queryLinks.surfaces.${surface}`),
        })
      }
      heading={t("relationshipRow.queryLinks.heading")}
      testIdPrefix="metric"
    />
  );
}
