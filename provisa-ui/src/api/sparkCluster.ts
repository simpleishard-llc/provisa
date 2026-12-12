// Copyright (c) 2026 Kenneth Stott
// Canary: 8d2f4b61-7a39-4e05-b1c8-3e9a6d0f5c27
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2225: the organisation's default Spark cluster -- the cluster a Spark source connects to
// when it names no cluster of its own -- set by an organisation administrator, with a
// connection test.

import { requestFailed, serverMessage } from "../i18n/serverMessage";

const API_BASE = import.meta.env.VITE_API_BASE || "";

export interface SparkCluster {
  /** A Spark Connect address: sc://host:15002. */
  address: string;
  /** A ${secret:NAME} reference to the token, or null when the cluster takes none. */
  credential: string | null;
}

/** The cluster a source naming none runs on now. */
export interface SparkClusterInUse {
  /** "organisation", "local_test", or null when none is configured. */
  origin: "organisation" | "local_test" | null;
  /** "local test cluster" for the demo's one-node Spark. */
  label?: string | null;
  /** host:port. */
  target?: string;
  /** Why there is none. */
  detail?: string;
}

export interface SparkClusterState {
  cluster: SparkCluster | null;
  in_use: SparkClusterInUse;
}

export interface SparkClusterTest {
  ok: true;
  spark_version: string;
  target: string;
}

async function ok<T>(res: Response, op: string): Promise<T> {
  if (!res.ok) {
    const data = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(serverMessage(data, requestFailed(op, res.status)));
  }
  return res.json() as Promise<T>;
}

const base = (orgId: string) => `${API_BASE}/admin/orgs/${encodeURIComponent(orgId)}/spark-cluster`;

const json = (method: string, body: unknown): RequestInit => ({
  method,
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

export async function fetchSparkCluster(orgId: string): Promise<SparkClusterState> {
  return ok(await fetch(base(orgId)), "fetchSparkCluster");
}

export async function saveSparkCluster(
  orgId: string,
  body: SparkCluster,
): Promise<SparkClusterState> {
  return ok(await fetch(base(orgId), json("PUT", body)), "saveSparkCluster");
}

export async function deleteSparkCluster(orgId: string): Promise<void> {
  await ok(await fetch(base(orgId), { method: "DELETE" }), "deleteSparkCluster");
}

/** Call the cluster as entered; an empty address tests the one a source naming none uses. */
export async function testSparkCluster(
  orgId: string,
  body: SparkCluster,
): Promise<SparkClusterTest> {
  return ok(await fetch(`${base(orgId)}/test`, json("POST", body)), "testSparkCluster");
}

/** The cluster a Spark source naming none connects to, for the source form: open to whoever
 * registers sources, where the setting itself is its administrator's. */
export async function fetchSparkClusterInUse(orgId: string): Promise<SparkClusterInUse> {
  return ok(await fetch(`${base(orgId)}/in-use`), "fetchSparkClusterInUse");
}
