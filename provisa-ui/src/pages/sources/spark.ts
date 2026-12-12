// Copyright (c) 2026 Kenneth Stott
// Canary: 4b8e2d17-6c3a-4f95-a0d1-9e7c5b3f2a68
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2272: a Spark source's cluster is its `cluster` connection hint, the one sc:// address its
// fields compose (provisa/executor/drivers/spark_connect.py SparkConnectDriver.configure reads
// it). Left blank, the source runs on the organisation's default cluster, so no hint is saved.

import { hintKey } from "./descriptor";

export const SPARK = "spark";
// REQ-2114: the key is the descriptor's (provisa/api/admin/source_types.py).
export const SPARK_CLUSTER = hintKey(SPARK, "cluster");

/** The hints a form saves: the cluster, when the source names one of its own. */
export function sparkHints(fields: Record<string, string>): Record<string, string> {
  const cluster = (fields[SPARK_CLUSTER] ?? "").trim();
  return cluster ? { [SPARK_CLUSTER]: cluster } : {};
}

/** A saved source's hints into the form's fields. */
export function sparkFields(hints: Record<string, unknown> | null): Record<string, string> {
  const cluster = hints?.[SPARK_CLUSTER];
  return cluster ? { [SPARK_CLUSTER]: String(cluster) } : {};
}
