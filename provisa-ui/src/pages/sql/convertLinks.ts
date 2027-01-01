// Copyright (c) 2026 Kenneth Stott
// Canary: af3a3516-7348-4b6c-aaef-6db47fc3f2b5
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2377: a SQL statement's equivalents, as the server converts them (POST /data/sql/convert),
// each as the text it shows and the Explore hand-off that opens it in its explorer, run at once:
// GraphQL, REST, JSON:API, gRPC and MCP, served from GraphQL, then Cypher and SPARQL. A surface
// with no equivalent carries why, and the clause with none there when one is to blame.

import type { TFunction } from "i18next";
import type { GrpcCall, McpCall, SqlConversion, SqlEquivalent } from "../../api/admin";
import type { McpAsk } from "../../components/commands/commandQueries";
import type { QueryLink } from "../../components/relationships/relationshipQueries";
import { explorerHandoff } from "../../lib/explorerHandoff";
import { grpcMethod } from "../data-products/tableExamples";

/** The surfaces a conversion answers, in the order they are shown. */
export const CONVERT_SURFACES = [
  "graphql",
  "rest",
  "jsonapi",
  "grpc",
  "mcp",
  "cypher",
  "sparql",
] as const;
export type ConvertSurface = (typeof CONVERT_SURFACES)[number];

/** One surface's equivalent: its text and its hand-off, or what has none there. */
export type Converted =
  | { surface: ConvertSurface; text: string; link: QueryLink; firstPage?: FirstPage }
  | { surface: ConvertSurface; clause: string | null; reason: string };

/** The first page a JSON:API request is, where the statement reads more rows than one holds. */
export type FirstPage = NonNullable<SqlConversion["jsonapi"]["first_page"]>;

/** What ``page`` says to a reader, in their language. */
export function firstPageSaid(
  { rows, limit, linked }: FirstPage,
  t: TFunction,
  language: string,
): string {
  const n = (count: number) => count.toLocaleString(language);
  if (limit === null) {
    return t(linked ? "sqlConvert.firstPage" : "sqlConvert.firstGroups", { rows: n(rows) });
  }
  const said = linked ? "sqlConvert.firstPageOfLimit" : "sqlConvert.firstGroupsOfLimit";
  return t(said, { rows: n(rows), limit: n(limit) });
}

/** The explorer each text surface opens in, and the key its hand-off carries the text under. */
const EXPLORER: Record<Exclude<ConvertSurface, "grpc" | "mcp">, [string, string]> = {
  graphql: ["/query", "query"],
  rest: ["/openapi", "openApiUrl"],
  jsonapi: ["/jsonapi", "jsonapiUrl"],
  cypher: ["/graph", "query"],
  sparql: ["/sparql", "query"],
};

const run = (to: string, key: string, text: string): QueryLink => ({
  to,
  state: explorerHandoff(to, { [key]: text }, null),
});

function grpcLink(call: GrpcCall): QueryLink {
  return {
    to: "/grpc",
    state: {
      grpcMethod: grpcMethod(call.root_field, call.variant),
      grpcBody: call.body,
      autoRun: true,
    },
  };
}

function mcpLink(call: McpCall, mcpAsk: McpAsk): QueryLink {
  return {
    to: "/explore",
    state: { mcpQuestion: mcpAsk(call.tool, JSON.stringify(call.arguments)) },
  };
}

function refused(surface: ConvertSurface, e: SqlEquivalent<unknown>): Converted {
  if (e.reason === null) {
    throw new Error(`the server answered ${surface} with neither a query nor a reason`);
  }
  return { surface, clause: e.clause, reason: e.reason };
}

/** The surfaces served from GraphQL as a request of their own. */
type ServedSurface = "rest" | "jsonapi" | "grpc";
/** A read as the server writes it on each of those. */
export type ServedRequests = Pick<SqlConversion, ServedSurface>;

/** The request a read is on ``surface``, and its link, or why it has none there. */
export function servedLink(surface: ServedSurface, requests: ServedRequests): Converted {
  if (surface === "grpc") {
    const call = requests.grpc.query;
    if (call === null) return refused(surface, requests.grpc);
    const method = grpcMethod(call.root_field, call.variant);
    return {
      surface,
      text: `${method}\n${JSON.stringify(call.body, null, 2)}`,
      link: grpcLink(call),
    };
  }
  const text = requests[surface].query;
  if (text === null) return refused(surface, requests[surface]);
  const [to, key] = EXPLORER[surface];
  const link = run(to, key, text);
  if (surface === "jsonapi" && requests.jsonapi.first_page !== null) {
    return { surface, text, link, firstPage: requests.jsonapi.first_page };
  }
  return { surface, text, link };
}

/** Each surface's equivalent in ``conversion``, in CONVERT_SURFACES order. ``mcpAsk`` words the
 *  MCP chat's request. */
export function convertedLinks(conversion: SqlConversion, mcpAsk: McpAsk): Converted[] {
  return CONVERT_SURFACES.map((surface): Converted => {
    if (surface === "rest" || surface === "jsonapi" || surface === "grpc") {
      return servedLink(surface, conversion);
    }
    if (surface === "mcp") {
      const call = conversion.mcp.query;
      if (call === null) return refused(surface, conversion.mcp);
      return {
        surface,
        text: `${call.tool} ${JSON.stringify(call.arguments, null, 2)}`,
        link: mcpLink(call, mcpAsk),
      };
    }
    const e = conversion[surface];
    const text = e.query;
    if (text === null) return refused(surface, e);
    const [to, key] = EXPLORER[surface];
    return { surface, text, link: run(to, key, text) };
  });
}
