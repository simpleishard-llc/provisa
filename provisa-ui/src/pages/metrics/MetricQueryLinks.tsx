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
// per surface the metric is served on to the acting role (metricQueries.ts). Choosing one asks
// for the grain and filter (CommandArgumentsModal, both optional), then opens that Explore tab
// with the metric's query filled in and run.

import { useState } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router-dom";
import { QuerySurfaceRow } from "../../components/relationships/RelationshipQueryLinks";
import { useRelationshipSurfaces } from "../../components/relationships/useRelationshipSurfaces";
import { CommandArgumentsModal } from "../../components/commands/CommandArgumentsModal";
import { servedCommand, type ArgValue } from "../../components/commands/commandQueries";
import {
  METRIC_READ_ARGUMENTS,
  QUERY_METRIC,
  metricQueryLink,
  metricRead,
  metricSurfaces,
  type MetricSurface,
} from "./metricQueries";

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
  const [asking, setAsking] = useState<MetricSurface | null>(null);
  if (!actingRole) return null;
  const served = graph ? servedCommand(graph.commands, QUERY_METRIC) : null;
  const surfaces = metricSurfaces(served, reader);
  const open = (surface: MetricSurface, values: Record<string, ArgValue>) => {
    const link = metricQueryLink(
      surface,
      metric,
      served,
      reader,
      metricRead(values),
      (tool, args) => t("commandQuery.mcpAsk", { tool, args }),
    );
    navigate(link.to, { state: link.state });
  };
  return (
    <>
      <QuerySurfaceRow
        surfaces={surfaces}
        onChoose={setAsking}
        labelOf={(surface) =>
          t("metricsPage.queryLink", {
            name: metric,
            surface: t(`relationshipRow.queryLinks.surfaces.${surface}`),
          })
        }
        heading={t("relationshipRow.queryLinks.heading")}
        testIdPrefix="metric"
      />
      {asking !== null && (
        <CommandArgumentsModal
          call={{ name: metric, kind: "query", arguments: METRIC_READ_ARGUMENTS }}
          surface={asking}
          tables={[]}
          onOpen={(values) => {
            setAsking(null);
            open(asking, values);
          }}
          onClose={() => setAsking(null)}
        />
      )}
    </>
  );
}
