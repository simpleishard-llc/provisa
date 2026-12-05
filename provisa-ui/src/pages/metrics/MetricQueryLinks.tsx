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
// 2026-12-04). Beside it an optional grain (amended 2026-12-04): a picker of the metric's
// dimensions as the server states them; with any chosen, the link opens the same surface's query
// grouped by them. Choosing nothing is never required.

import { useEffect, useState } from "react";
import { Group, Text } from "@mantine/core";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router-dom";
import { FormField, FormLayout } from "../../components/form/FormLayout";
import { MultiSelect } from "../../components/MultiSelect";
import { QuerySurfaceRow } from "../../components/relationships/RelationshipQueryLinks";
import { useRelationshipSurfaces } from "../../components/relationships/useRelationshipSurfaces";
import { servedCommand } from "../../components/commands/commandQueries";
import { convertSql } from "../../api/admin";
import {
  QUERY_METRIC,
  dimensionLabel,
  metricQueryLink,
  metricSql,
  metricSurfaces,
  type MetricSurface,
} from "./metricQueries";

export function MetricQueryLinks({
  metric,
  dimensions,
  actingRole,
}: {
  metric: string;
  /** The metric's dimensions as the server states them (Metric.dimensions), each table.column or
   *  a role-playing dimension's path.table.column; the picker shows dimensionLabel, sends the name. */
  dimensions: readonly string[];
  /** The role Explore runs as: every metric the list shows is one it reads. */
  actingRole: string | null;
}) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { reader, graph } = useRelationshipSurfaces(actingRole);
  const [grain, setGrain] = useState<string[]>([]);
  // REQ-2377: the metric's SQL at the chosen grain converted to GraphQL, as last answered: its
  // GraphQL query (null where it has no GraphQL equivalent: no GraphQL link is offered then), or
  // why the conversion could not be asked for. An answer for another grain is no answer.
  const [converted, setConverted] = useState<{
    sql: string;
    graphql: string | null;
    error: string | null;
  } | null>(null);
  const sql = metricSql(metric, grain);
  useEffect(() => {
    if (!actingRole) return;
    let live = true;
    convertSql(sql, actingRole)
      .then((conversion) => {
        if (live) setConverted({ sql, graphql: conversion.graphql.query, error: null });
      })
      .catch((e: unknown) => {
        if (live)
          setConverted({ sql, graphql: null, error: e instanceof Error ? e.message : String(e) });
      });
    return () => {
      live = false;
    };
  }, [sql, actingRole]);
  const current = converted?.sql === sql ? converted : null;
  const graphql = current?.graphql ?? null;
  const convertError = current?.error ?? null;
  if (!actingRole) return null;
  const served = graph ? servedCommand(graph.commands, QUERY_METRIC) : null;
  const surfaces = metricSurfaces(served, reader, graphql);
  if (surfaces.length === 0) return null;
  const open = (surface: MetricSurface) => {
    const link = metricQueryLink(
      surface,
      metric,
      grain,
      served,
      reader,
      (tool, args) => t("commandQuery.mcpAsk", { tool, args }),
      graphql,
    );
    navigate(link.to, { state: link.state });
  };
  return (
    <Group align="flex-start" gap="md" wrap="wrap" data-testid="metric-query-it">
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
      {convertError !== null && (
        <Text size="xs" c="red" role="alert" data-testid="metric-graphql-error">
          {convertError}
        </Text>
      )}
      {dimensions.length > 0 && (
        <FormLayout style={{ flex: "1 1 16rem" }}>
          <FormField size="long" hint={t("metricsPage.queryGrainHint")}>
            <MultiSelect
              label={t("metricsPage.queryGrain")}
              options={dimensions.map((d) => ({ id: d, label: dimensionLabel(d) }))}
              value={grain}
              onChange={setGrain}
            />
          </FormField>
        </FormLayout>
      )}
    </Group>
  );
}
