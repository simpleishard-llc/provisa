// Copyright (c) 2026 Kenneth Stott
// Canary: 8d3f1a67-2c94-4e5b-b071-9a6e4c2d8f13
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1159 (amended 2026-11-27): a command's call on each surface it is served on, as an Explore
// hand-off with its arguments filled in. SQL calls it in FROM by its SQL name, GraphQL by the field
// the role's schema gives it, Cypher with a CALL of its Cypher name, REST at its command path (a
// read a GET with each argument a query parameter, a write a POST with them as the body), and gRPC
// by its GraphQL binding (the name CallCommand binds it by, served as its gRPC name) with its
// arguments. A relation argument is the one value the argument takes on
// every surface: a table reference, the text of a query, or rows (their JSON text where a surface
// takes a string, the array itself where it takes JSON). JSON:API calls it at its command path too:
// a read a GET with each argument a query parameter, a write a POST with them as the body's meta.
// MCP calls it as the tool its MCP binding names (a system command's tool face), asked in the MCP
// chat, whose call_command tool calls a command's tool by that name. A SQL expression function
// (REQ-2168) answers one value, so SQL selects it and Cypher returns it rather than calling it as a
// procedure. A command its role's GraphQL schema has no field for is called on SQL, Cypher and MCP
// only: GraphQL, gRPC (which takes the GraphQL name), REST and JSON:API offer only GraphQL's
// commands. A read runs on opening; a write only when Run is pressed. SPARQL has no call of a
// command, so it is not offered.

import type { ActionArg } from "../../api/actions";
import type { MetaReader } from "../../api/metaGraph";
import type { QueryLink, QuerySurface } from "../relationships/relationshipQueries";
import { toIrType } from "../../irTypes";
import { explorerHandoff } from "../../lib/explorerHandoff";

/** A command the role may use, as /data/graph-schema lists it. */
export interface ServedCommand {
  command: string;
  domain_id: string;
  /** Its implementation kind: ``sql_expression`` answers one value (REQ-2168). */
  impl_kind: string | null;
  /** The root type its field is on: the schema's query type for a read, mutation for a write;
   *  null when the role's GraphQL schema has no field for it (excluded from GraphQL). */
  graphql_root: string | null;
  graphql_field: string | null;
  /** Its name in each language a call names it by; null where it is not offered (REQ-2168).
   *  gRPC's is the command's GraphQL binding, the name CallCommand binds it by. */
  names: {
    sql: string | null;
    cypher: string | null;
    rest: string | null;
    mcp: string | null;
    grpc: string | null;
  };
}

/** The surfaces a command is called on, in the order a table's links are drawn. */
export const COMMAND_SURFACES = [
  "cypher",
  "sql",
  "graphql",
  "rest",
  "grpc",
  "jsonapi",
  "mcp",
] as const;
export type CommandSurface = (typeof COMMAND_SURFACES)[number] & QuerySurface;

/** A command as its call is written: its registered name, its kind and its arguments. */
export interface CommandCall {
  name: string;
  kind: string;
  arguments: ActionArg[];
}

/** One argument's value as the argument form gives it: a scalar typed as the argument is, or a
 *  relation as its one value (``text``) and, given as rows, the rows themselves. */
export type ArgValue =
  | { kind: "scalar"; value: unknown }
  | { kind: "relation"; text: string; rows: Record<string, unknown>[] | null };

/** A relation argument: one that takes a table (REQ-885 arg kinds table_ref and result_set). */
export const isRelationArg = (a: ActionArg): boolean =>
  a.argKind === "table_ref" || a.argKind === "result_set";

/** ``name``'s entry among the commands the role is served; null when it is not served one. */
export function servedCommand(
  served: readonly ServedCommand[] | null,
  name: string,
): ServedCommand | null {
  return served?.find((c) => c.command === name) ?? null;
}

/** The surfaces ``served`` is called on; none when the role is not served the command. GraphQL
 *  needs the role's schema to select what the command answers; it, gRPC, REST and JSON:API need
 *  the schema's field for the command. */
export function commandSurfaces(
  served: ServedCommand | null,
  reader: MetaReader | null,
): CommandSurface[] {
  if (served === null) return [];
  const field = served.graphql_field !== null;
  const offered: Record<CommandSurface, boolean> = {
    cypher: served.names.cypher !== null,
    sql: served.names.sql !== null,
    graphql: field && reader !== null,
    rest: field && served.names.rest !== null,
    // gRPC names a command by its GraphQL binding, served only for a command with a field.
    grpc: served.names.grpc !== null,
    // The JSON:API command route is bound by the command's REST name (generator.py command_at).
    jsonapi: field && served.names.rest !== null,
    mcp: served.names.mcp !== null,
  };
  return COMMAND_SURFACES.filter((s) => offered[s]);
}

/** Each argument the call passes, in declared order: those given (a left-out one with a default
 *  takes it on the server). */
function given(call: CommandCall, values: Record<string, ArgValue>): [string, ArgValue][] {
  return call.arguments.filter((a) => a.name in values).map((a) => [a.name, values[a.name]]);
}

/** A value as a surface that takes JSON passes it: rows as the array, a scalar as itself. */
const jsonValue = (v: ArgValue): unknown =>
  v.kind === "scalar" ? v.value : v.rows !== null ? v.rows : v.text;

/** A value as a surface that takes it as a literal passes it: a relation as its text. */
const plainValue = (v: ArgValue): unknown => (v.kind === "scalar" ? v.value : v.text);

/** A text as a SQL literal. */
export const sqlString = (s: string) => `'${s.replace(/'/g, "''")}'`;

function sqlLiteral(v: unknown): string {
  if (v === null) return "null";
  if (typeof v === "number" || typeof v === "boolean") return String(v);
  if (typeof v === "string") return sqlString(v);
  return sqlString(JSON.stringify(v));
}

/** The IR types whose value SQL writes as a number. */
export const NUMBER_TYPES = new Set([
  "smallint",
  "integer",
  "bigint",
  "float",
  "double",
  "numeric",
]);
/** A number's text as SQL writes it unquoted: digits, a point, an exponent. */
const SQL_NUMBER = /^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$/;
/** The IR types SQL writes as a typed literal: the type's name before the quoted text. */
const TYPED_LITERALS: Record<string, string> = {
  date: "DATE",
  time: "TIME",
  timestamp: "TIMESTAMP",
  timestamptz: "TIMESTAMPTZ",
  interval: "INTERVAL",
  uuid: "UUID",
};

/** A scalar argument as a SQL literal of its declared ``type``: a number unquoted (an exact
 *  numeric's text as written), a boolean as true or false, a date or a time as a typed literal,
 *  text quoted (REQ-1159). */
export function sqlTypedLiteral(type: string, v: unknown): string {
  if (v === null) return "null";
  // A number SQL has no unquoted spelling of: its quoted text, which the type reads.
  if (typeof v === "number" && !Number.isFinite(v)) return sqlString(String(v));
  const ir = toIrType(type);
  if (NUMBER_TYPES.has(ir) && typeof v === "string" && SQL_NUMBER.test(v.trim())) return v.trim();
  const typed = TYPED_LITERALS[ir];
  if (typed !== undefined && typeof v === "string") return `${typed} ${sqlString(v)}`;
  return sqlLiteral(v);
}

function graphqlLiteral(v: unknown): string {
  if (v === null) return "null";
  if (Array.isArray(v)) return `[${v.map(graphqlLiteral).join(", ")}]`;
  if (typeof v === "object") {
    const fields = Object.entries(v as Record<string, unknown>).map(
      ([k, x]) => `${k}: ${graphqlLiteral(x)}`,
    );
    return `{${fields.join(", ")}}`;
  }
  return JSON.stringify(v);
}

const cypherString = (s: string) => `'${s.replace(/\\/g, "\\\\").replace(/'/g, "\\'")}'`;

function cypherLiteral(v: unknown): string {
  if (v === null) return "null";
  if (typeof v === "number" || typeof v === "boolean") return String(v);
  if (typeof v === "string") return cypherString(v);
  if (Array.isArray(v)) return `[${v.map(cypherLiteral).join(", ")}]`;
  const fields = Object.entries(v as Record<string, unknown>).map(
    ([k, x]) => `\`${k.replace(/`/g, "``")}\`: ${cypherLiteral(x)}`,
  );
  return `{${fields.join(", ")}}`;
}

/** A REST read's query parameter: text as written, any other value as its JSON literal
 *  (provisa/api/command_fields.py argument_values). */
const restParam = (v: unknown): string => (typeof v === "string" ? v : JSON.stringify(v));

/** The name ``served`` is called by in ``language``; it is offered there (commandSurfaces). */
function nameIn(served: ServedCommand, language: keyof ServedCommand["names"]): string {
  const name = served.names[language];
  if (name === null) throw new Error(`${served.command} is not offered in ${language}`);
  return name;
}

/** The GraphQL call: the served field with its arguments, and the columns the role reads of
 *  what it answers (none for a scalar answer). */
function graphqlCall(
  served: ServedCommand,
  reader: MetaReader,
  args: [string, ArgValue][],
  write: boolean,
): string {
  if (served.graphql_root === null || served.graphql_field === null) {
    throw new Error(`${served.command} has no GraphQL field`);
  }
  const answers = reader.schema.exact(served.graphql_root, served.graphql_field)?.type ?? null;
  const columns = answers ? reader.schema.scalars(answers) : [];
  const argText =
    args.length > 0
      ? `(${args.map(([n, v]) => `${n}: ${graphqlLiteral(plainValue(v))}`).join(", ")})`
      : "";
  const selection = columns.length > 0 ? ` { ${columns.join(" ")} }` : "";
  return `${write ? "mutation" : "query"} { ${served.graphql_field}${argText}${selection} }`;
}

/** The Explore MCP chat's tool that calls a command's MCP tool by name (api/mcp/chat.py _TOOLS). */
export const CALL_COMMAND_TOOL = "call_command";

/** The MCP chat's request to call ``tool`` with ``args`` (their JSON text), in the user's language. */
export type McpAsk = (tool: string, args: string) => string;

/** ``call`` on ``surface``, its arguments ``values``, as an Explore hand-off. ``mcpAsk`` words the
 *  MCP chat's request. */
export function commandQueryLink(
  surface: CommandSurface,
  call: CommandCall,
  served: ServedCommand,
  reader: MetaReader | null,
  values: Record<string, ArgValue>,
  mcpAsk: McpAsk,
): QueryLink {
  const write = call.kind !== "query";
  const autoRun = !write;
  const args = given(call, values);
  const expression = served.impl_kind === "sql_expression";
  switch (surface) {
    case "sql": {
      const list = call.arguments
        .filter((a) => a.name in values)
        .map((a) => {
          const v = values[a.name];
          return v.kind === "scalar" ? sqlTypedLiteral(a.type, v.value) : sqlLiteral(plainValue(v));
        })
        .join(", ");
      const called = `${nameIn(served, "sql")}(${list})`;
      return {
        to: "/sql",
        state: { sql: expression ? `select ${called}` : `select * from ${called}`, autoRun },
      };
    }
    case "cypher": {
      const list = args.map(([, v]) => cypherLiteral(plainValue(v))).join(", ");
      return {
        to: "/graph",
        state: explorerHandoff(
          "/graph",
          { query: `${expression ? "RETURN" : "CALL"} ${nameIn(served, "cypher")}(${list})` },
          write ? "write" : null,
        ),
      };
    }
    case "graphql": {
      if (reader === null) throw new Error("GraphQL needs the role's schema");
      return { to: "/query", state: { query: graphqlCall(served, reader, args, write), autoRun } };
    }
    case "rest": {
      const path = `/data/rest/${served.domain_id}/commands/${nameIn(served, "rest")}`;
      if (write) {
        const body = Object.fromEntries(args.map(([n, v]) => [n, jsonValue(v)]));
        return {
          to: "/openapi",
          state: { openApiUrl: `POST ${path}`, openApiBody: body, autoRun },
        };
      }
      const params = new URLSearchParams(args.map(([n, v]) => [n, restParam(plainValue(v))]));
      const query = params.toString();
      return {
        to: "/openapi",
        state: { openApiUrl: `GET ${path}${query ? `?${query}` : ""}`, autoRun },
      };
    }
    case "jsonapi": {
      const state = {
        jsonapiCommand: nameIn(served, "rest"),
        jsonapiDomain: served.domain_id,
        jsonapiWrite: write,
        autoRun,
      };
      return {
        to: "/jsonapi",
        state: {
          ...state,
          jsonapiArgs: Object.fromEntries(
            args.map(([n, v]) => [n, write ? jsonValue(v) : plainValue(v)]),
          ),
        },
      };
    }
    case "grpc": {
      const name = nameIn(served, "grpc");
      const body = { name, args: Object.fromEntries(args.map(([n, v]) => [n, jsonValue(v)])) };
      return { to: "/grpc", state: { grpcCommand: name, grpcBody: body, autoRun } };
    }
    case "mcp": {
      const ask = mcpAsk(
        CALL_COMMAND_TOOL,
        JSON.stringify({
          name: nameIn(served, "mcp"),
          arguments: Object.fromEntries(args.map(([n, v]) => [n, jsonValue(v)])),
        }),
      );
      // The MCP chat sends a read's request at once; a write's waits in the draft for Send.
      return { to: "/explore", state: write ? { mcpDraft: ask } : { mcpQuestion: ask } };
    }
  }
}
