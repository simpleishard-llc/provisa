// Copyright (c) 2026 Kenneth Stott
// Canary: a96569e7-5f7e-4743-a5ae-ca77b603c0b3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useQuery, useMutation } from "@apollo/client/react";
import type { DatasetMetric, Metric, MutationResult } from "../types/admin";
import {
  MetricsQuery as METRICS_QUERY,
  CreateMetric as CREATE_METRIC_MUTATION,
  UpdateMetric as UPDATE_METRIC_MUTATION,
  DeleteMetric as DELETE_METRIC_MUTATION,
  TableMetricsQuery as TABLE_METRICS_QUERY,
} from "./admin.graphql";
import { useShownTableQueries } from "./useTableQueries";

// REQ-1317: registered semantic metrics.
const NO_METRICS: Metric[] = [];

export function useMetrics() {
  const { data, loading, error, refetch } = useQuery<{ metrics: Metric[] }>(METRICS_QUERY, {
    fetchPolicy: "cache-and-network",
  });
  return {
    metrics: data?.metrics ?? NO_METRICS,
    loading,
    error,
    refetch,
  };
}

export interface MetricInput {
  name: string;
  expression: string;
  datatype?: string | null;
  description?: string | null;
  aiContext?: string | null;
  visibleTo?: string[];
  term?: string | null; // REQ-2243
  owners?: string[]; // REQ-2342: the people its Owner field names; omitted keeps them
  public?: boolean; // REQ-2319: listed in every domain; omitted keeps it, and a new one is not
}

// REQ-2243: the governed metrics a dataset uses, as the caller's role may see them.
export function useTableMetrics(tableId: number) {
  const { data, loading, error } = useQuery<{ tableMetrics: DatasetMetric[] }>(
    TABLE_METRICS_QUERY,
    { variables: { tableId }, fetchPolicy: "cache-and-network" },
  );
  return { metrics: data?.tableMetrics, loading, error };
}

export function useUpsertMetric() {
  const refetchTables = useShownTableQueries();
  // The save is done when the list holds the metric: the page opens it straight away.
  const saved = {
    refetchQueries: () => [{ query: METRICS_QUERY }, ...refetchTables()],
    awaitRefetchQueries: true,
  };
  const [createMetric, { loading: creating }] = useMutation<{ createMetric: MutationResult }>(
    CREATE_METRIC_MUTATION,
    saved,
  );
  const [updateMetric, { loading: updating }] = useMutation<{ updateMetric: MutationResult }>(
    UPDATE_METRIC_MUTATION,
    saved,
  );
  return {
    /** A new metric is created (a name that exists is refused); one that exists is updated. */
    upsertMetric: async (input: MetricInput, isNew: boolean) => {
      if (isNew) {
        const result = await createMetric({ variables: { input } });
        return (result.data?.createMetric ?? { success: false, message: "" }) as MutationResult;
      }
      const result = await updateMetric({ variables: { input } });
      return (result.data?.updateMetric ?? { success: false, message: "" }) as MutationResult;
    },
    loading: creating || updating,
  };
}

export function useDeleteMetric() {
  const refetchTables = useShownTableQueries();
  const [deleteMetric, { loading }] = useMutation<{ deleteMetric: MutationResult }>(
    DELETE_METRIC_MUTATION,
    { refetchQueries: () => [{ query: METRICS_QUERY }, ...refetchTables()] },
  );
  return {
    deleteMetric: async (name: string) => {
      const result = await deleteMetric({ variables: { name } });
      return (result.data?.deleteMetric ?? { success: false, message: "" }) as MutationResult;
    },
    loading,
  };
}
