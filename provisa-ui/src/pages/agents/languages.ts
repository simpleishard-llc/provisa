// Copyright (c) 2026 Kenneth Stott
// Canary: d4c31f6c-0dca-45a7-8b2e-bee13b800551
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2465: the languages an answer's queries are written in: their names, and the Explore page that
// opens a query of each.

import type { Target } from "../nl/answer";

export const LANGUAGE_NAMES: Record<string, string> = {
  sql: "SQL",
  cypher: "Cypher",
  graphql: "GraphQL",
  grpc: "gRPC",
  jsonapi: "JSON:API",
  openapi: "OpenAPI",
};

export const EXPLORER_ROUTES: Record<Target, { path: string; stateKey: string }> = {
  sql: { path: "/sql", stateKey: "sql" },
  graphql: { path: "/query", stateKey: "query" },
  cypher: { path: "/graph", stateKey: "query" },
  grpc: { path: "/grpc", stateKey: "grpcMethod" },
  jsonapi: { path: "/jsonapi", stateKey: "jsonapiUrl" },
  openapi: { path: "/openapi", stateKey: "openApiUrl" },
};
