// Copyright (c) 2026 Kenneth Stott
// Canary: 0cea7b2b-a366-4bb2-b37c-63267ff59349
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The live sources the source-to-query e2e (REQ-1671) configures through the UI. Each is the same
// demo/sources/<name> unit the --source flag of start-ui-install.sh provisions, through the same
// entry point (demo/sources/provision.py), under the provisa-e2e project prefix (override via
// PROVISA_E2E_DEMO_PREFIX, see below) on e2e-only ports so a running demo and a running e2e never
// collide. Each is up only for the cases that read it (source-to-query.spec.ts readsDemoSource),
// in the one-worker project, whose pages load while no container starts or stops; the one the core
// project reads (chinook) is started by globalSetup.
//
// REQ-1772: the prefix (and neo4j-container.ts's own container name) was hardcoded, so two
// concurrent core-lane runs on the same host — e.g. two agents/sessions each running their own
// isolated e2e suite — raced the SAME literal Docker project/container/network names regardless
// of their own PROVISA_E2E_UI_PORT/API_PORT/DATA_DIR isolation (which none of this touches).
// PROVISA_E2E_DEMO_PREFIX overrides it; default is unchanged so every existing caller (CI,
// local runs) behaves exactly as before.

import { execFileSync } from "child_process";
import path from "path";
import { fileURLToPath } from "url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");

// Every host port the UI e2e publishes a container on or listens on itself, but for the backends' own
// (playwright.config.ts). Two rules, held by tests/unit/test_e2e_host_ports.py:
//   - below 32768: Linux gives outgoing connections a local port from 32768-60999, so a port in there
//     can be taken when its container starts (run 51246647148, Neo4j's 37474), and
//     net.ipv4.ip_local_reserved_ports frees none that a socket already has;
//   - used by no other stack of this repository: local-dev's demo sources, the named demos, the
//     integration stacks, provisa/core/port_lease.py. 31200-31999 is the test stacks' own span
//     (31400 on: playwright.config.ts PGWIRE_PORTS_BASE; 31901 on: docker-compose.test.yml).
export const E2E_HOST_PORTS = {
  shared: {
    neo4jHttp: 31201,
    neo4jBolt: 31202,
    mongo: 31203,
    elasticsearch: 31204,
    redis: 31205,
    cassandra: 31206,
    sparql: 31207,
    prometheus: 31208,
    chinook: 31209,
    splunk: 31210,
    splunkHec: 31211,
  },
  sourceToQuery: {
    mysql: 31221,
    trino: 31222,
  },
  communityExt: {
    firebird: 31226,
    airport: 31227,
  },
  exasol: {
    exasol: 31231,
  },
  genericRdbms: {
    mariadb: 31241,
    tidb: 31242,
    cockroachdb: 31243,
    yugabytedb: 31244,
    clickhouse: 31245,
    sqlserver: 31246,
    oracle: 31247,
    greenplum: 31248,
    postgresql: 31249,
    saphana: 31250,
    saphanaSystemDb: 31251,
    saphanaSystemDbSql: 31252,
  },
  olapLake: {
    hiveserver2: 31261,
  },
  olapLakeTrino: {
    pinotController: 31266,
    pinotBroker: 31267,
    druidCoordinator: 31268,
    druidBroker: 31269,
  },
  streaming: {
    rss: 31276,
    websocket: 31277,
    kafka: 31278,
    kafkaSchemaRegistry: 31279,
  },
  specialCases: {
    grpcRemote: 31286,
  },
  splunkConnector: {
    management: 31291,
  },
  benchSetup: {
    postgresql: 31296,
    hasura: 31297,
  },
  engineSwap: {
    firebird: 31301,
    airport: 31302,
    singlestore: 31303,
    exasol: 31304,
    grpcRemote: 31305,
    kafka: 31306,
    kafkaSchemaRegistry: 31307,
    rss: 31308,
    websocket: 31309,
    pinotController: 31310,
    pinotBroker: 31311,
    druidCoordinator: 31312,
    druidBroker: 31313,
    trino: 31314,
    saphanaSystemDb: 31315,
    saphanaSystemDbSql: 31316,
  },
  // Keyed by demo/sources/<name>: provisionSwapSource builds PROVISA_DEMO_<NAME>_PORT from the key.
  engineSwapRdbms: {
    postgresql: 31321,
    mysql: 31322,
    mariadb: 31323,
    sqlserver: 31324,
    oracle: 31325,
    cockroachdb: 31326,
    yugabytedb: 31327,
    greenplum: 31328,
    tidb: 31329,
    clickhouse: 31330,
    hiveserver2: 31331,
    saphana: 31332,
  },
};

export const E2E_NEO4J_HTTP_PORT = E2E_HOST_PORTS.shared.neo4jHttp;
export const E2E_NEO4J_BOLT_PORT = E2E_HOST_PORTS.shared.neo4jBolt;
export const E2E_MONGO_PORT = E2E_HOST_PORTS.shared.mongo;
export const E2E_ES_PORT = E2E_HOST_PORTS.shared.elasticsearch;
export const E2E_REDIS_PORT = E2E_HOST_PORTS.shared.redis;
export const E2E_CASSANDRA_PORT = E2E_HOST_PORTS.shared.cassandra;
export const E2E_SPARQL_PORT = E2E_HOST_PORTS.shared.sparql;
export const E2E_PROMETHEUS_PORT = E2E_HOST_PORTS.shared.prometheus;
export const E2E_CHINOOK_PORT = E2E_HOST_PORTS.shared.chinook;
export const E2E_SPLUNK_PORT = E2E_HOST_PORTS.shared.splunk;
export const E2E_SPLUNK_HEC_PORT = E2E_HOST_PORTS.shared.splunkHec;

export const DEMO_SOURCE_ENV: Record<string, string> = {
  PROVISA_DEMO_NEO4J_HTTP_PORT: String(E2E_NEO4J_HTTP_PORT),
  PROVISA_DEMO_NEO4J_BOLT_PORT: String(E2E_NEO4J_BOLT_PORT),
  PROVISA_DEMO_MONGO_PORT: String(E2E_MONGO_PORT),
  PROVISA_DEMO_ES_PORT: String(E2E_ES_PORT),
  PROVISA_DEMO_REDIS_PORT: String(E2E_REDIS_PORT),
  PROVISA_DEMO_CASSANDRA_PORT: String(E2E_CASSANDRA_PORT),
  PROVISA_DEMO_SPARQL_PORT: String(E2E_SPARQL_PORT),
  // The image's default is a fixed 4 GB heap, for an in-memory graph of a few thousand triples:
  // the provisioning lane's runner (16 GB) ran out of memory with every demo source up (run 40115205350).
  PROVISA_DEMO_SPARQL_JAVA_OPTIONS: "-Xmx512m -Xms128m",
  PROVISA_DEMO_PROMETHEUS_PORT: String(E2E_PROMETHEUS_PORT),
  PROVISA_DEMO_CHINOOK_PORT: String(E2E_CHINOOK_PORT),
  PROVISA_DEMO_SPLUNK_PORT: String(E2E_SPLUNK_PORT),
  PROVISA_DEMO_SPLUNK_HEC_PORT: String(E2E_SPLUNK_HEC_PORT),
};

// Every one of these is read by the native engine over localhost (REQ-1672 made Elasticsearch
// engine-independent), so they all belong to the core lane.
export const DEMO_SOURCES = [
  "neo4j",
  "mongodb",
  "elasticsearch",
  "redis",
  "cassandra",
  "sparql",
  "prometheus",
  "chinook", // a Postgres for the Hasura v2 import e2e (hasura-import.spec.ts)
  // Read through the bundled Calcite pgwire server the native engine ATTACHes (REQ-1690/1694).
  // Slowest of the set by far: a full Splunk init under amd64 emulation, ~3 minutes to a healthy
  // container before prime.py can seed its index and Data Model.
  "splunk",
] as const;
export type DemoSource = (typeof DEMO_SOURCES)[number];

const PROVISION = path.join(ROOT, "demo", "sources", "provision.py");
const PYTHON = path.join(ROOT, ".venv", "bin", "python");
// REQ-1772: see module comment above.
export const DEMO_PREFIX = process.env.PROVISA_E2E_DEMO_PREFIX ?? "provisa-e2e";

/** provision.py's arguments, one element each: never joined into a shell line, where a value
 * with a space (the Fuseki JVM options) split into two arguments (run 40119276840). */
export function provisionArgv(cmd: "up" | "down", names: readonly string[]): string[] {
  const env = Object.entries(DEMO_SOURCE_ENV).flatMap(([k, v]) => ["--env", `${k}=${v}`]);
  return [PROVISION, cmd, "--prefix", DEMO_PREFIX, ...env, ...names];
}

function provision(cmd: "up" | "down", names: readonly DemoSource[]): void {
  if (names.length === 0) return;
  execFileSync(PYTHON, provisionArgv(cmd, names), {
    stdio: "pipe",
    env: { ...process.env, ...DEMO_SOURCE_ENV },
  });
}

/**
 * Start and prime the given demo sources (default: every one). Blocks until each is healthy.
 * Core lane only. Callers that only need a subset (see global-setup.ts's resolve-needed-
 * sources.ts) should pass it explicitly rather than paying for containers nothing in the run
 * will touch — each of these is real, sizable memory (Splunk ~1.6GB, Cassandra ~1.4GB,
 * Elasticsearch ~1GB), not a rounding error next to the rest of a test run.
 */
export function startDemoSources(names: readonly DemoSource[] = DEMO_SOURCES): void {
  provision("up", names);
}

/**
 * Remove the given demo sources' containers and volumes (default: every one). A project that
 * was never started removes nothing, so passing the full list here is always safe regardless of
 * which subset startDemoSources() was actually called with. A removal that fails throws: it is a
 * container left holding the runner's memory.
 */
export function removeDemoSources(names: readonly DemoSource[] = DEMO_SOURCES): void {
  provision("down", names);
}
