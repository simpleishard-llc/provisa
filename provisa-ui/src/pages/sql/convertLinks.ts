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
import type {
  GrpcCall,
  JsonApiEquivalent,
  McpCall,
  ServedRequests,
  SqlConversion,
  SqlEquivalent,
} from "../../api/admin";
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

/** What has no equivalent on a surface, and why. */
type Refused<S> = { surface: S; clause: string | null; reason: string };

/** One surface's equivalent: its text and its hand-off, or what has none there. */
export type Converted<S = ConvertSurface> =
  { surface: S; text: string; link: QueryLink; firstPage?: FirstPage } | Refused<S>;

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
const EXPLORER: Record<Exclude<ConvertSurface, "grpc" | "mcp"> | "odata", [string, string]> = {
  graphql: ["/query", "query"],
  rest: ["/openapi", "openApiUrl"],
  jsonapi: ["/jsonapi", "jsonapiUrl"],
  odata: ["/odata", "odataUrl"],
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

function refused<S extends string>(surface: S, e: SqlEquivalent<unknown>): Refused<S> {
  if (e.reason === null) {
    throw new Error(`the server answered ${surface} with neither a query nor a reason`);
  }
  return { surface, clause: e.clause, reason: e.reason };
}

/** A text surface's equivalent, opened in its explorer and run. */
function textLink<S extends keyof typeof EXPLORER>(surface: S, e: SqlEquivalent): Converted<S> {
  if (e.query === null) return refused(surface, e);
  const [to, key] = EXPLORER[surface];
  return { surface, text: e.query, link: run(to, key, e.query) };
}

function jsonApiLink(e: JsonApiEquivalent): Converted<"jsonapi"> {
  const converted = textLink("jsonapi", e);
  return "link" in converted && e.first_page !== null
    ? { ...converted, firstPage: e.first_page }
    : converted;
}

function grpcCallLink(e: SqlEquivalent<GrpcCall>): Converted<"grpc"> {
  const call = e.query;
  if (call === null) return refused("grpc", e);
  const method = grpcMethod(call.root_field, call.variant);
  return {
    surface: "grpc",
    text: `${method}\n${JSON.stringify(call.body, null, 2)}`,
    link: grpcLink(call),
  };
}

/** The surfaces served from GraphQL as a request of their own. */
export type ServedSurface = keyof ServedRequests;

/** The request a read is on ``surface``, and its link, or why it has none there. */
export function servedLink(
  surface: ServedSurface,
  requests: ServedRequests,
): Converted<ServedSurface> {
  if (surface === "grpc") return grpcCallLink(requests.grpc);
  if (surface === "jsonapi") return jsonApiLink(requests.jsonapi);
  return textLink(surface, requests[surface]);
}

/** Each surface's equivalent in ``conversion``, in CONVERT_SURFACES order. ``mcpAsk`` words the
 *  MCP chat's request. */
export function convertedLinks(conversion: SqlConversion, mcpAsk: McpAsk): Converted[] {
  return CONVERT_SURFACES.map((surface): Converted => {
    if (surface === "grpc") return grpcCallLink(conversion.grpc);
    if (surface === "jsonapi") return jsonApiLink(conversion.jsonapi);
    if (surface === "mcp") {
      const call = conversion.mcp.query;
      if (call === null) return refused(surface, conversion.mcp);
      return {
        surface,
        text: `${call.tool} ${JSON.stringify(call.arguments, null, 2)}`,
        link: mcpLink(call, mcpAsk),
      };
    }
    return textLink(surface, conversion[surface]);
  });
}
