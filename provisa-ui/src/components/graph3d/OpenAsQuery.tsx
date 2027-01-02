// Copyright (c) 2026 Kenneth Stott
// Canary: 16574222-a0d2-4c00-8c9f-1a94bfa68d7b
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2136: a graph view's "Open as query" (→): the query the view runs, its filters inside it,
// opened ready to edit in the surface chosen -- GraphQL (the query itself), SQL (its compiled
// semantic SQL), Cypher or SPARQL (where its one root maps), and the same read on the OpenAPI (REST),
// JSON:API, gRPC and OData pages, each root field its own request, as the server writes it from the
// compiled read (CompileResult.apis). A focus (the page's search, or a node
// focused) is drawn as a neighbourhood the query does not state, so with one set the view does not
// open as its GraphQL, nor on those APIs. A view that says its own Cypher (the ontology's: its terms and their links,
// REQ-2174, and the meta elements its layers draw a single hop from each term, REQ-2136) opens as
// it in every state, focused or not, and as the SPARQL the server writes from that Cypher (its
// Cypher export, the one a GraphQL read's SPARQL is written by).

import { useState } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router-dom";
import { ActionIcon, Menu } from "@mantine/core";
import { ArrowRight } from "lucide-react";
import { useAuth } from "../../context/AuthContext";
import { useCompileQuery } from "../../hooks/useAdminQueries";
import type { CompileResult, ServedRequests } from "../../api/admin";
import { firstPageSaid, servedLink, type ServedSurface } from "../../pages/sql/convertLinks";
import { Tip } from "../Tip";
import type { QueryLanguage } from "./useOntology";
import { cypherAsSparql } from "./ontologyCypher";

/** What the query compiles to: its semantic SQL, its Cypher or why it has none, and its SPARQL or
 * why it has none. */
interface Compiled {
  sql: string;
  cypher: string | null;
  cypherError: string | null;
  sparql: string | null;
  /** Why there is no SPARQL: the root's own reason, or that the query has several roots. */
  sparqlWhy: "roots" | string | null;
  /** Each root field as the same read on each API. */
  roots: { field: string; apis: ServedRequests }[];
}

/** The APIs a GraphQL read opens on, in the order they are offered. */
const APIS: readonly ServedSurface[] = ["rest", "jsonapi", "grpc", "odata"];

function compiledOf(raw: CompileResult | { queries: CompileResult[] }): Compiled {
  const results = "queries" in raw ? raw.queries : [raw];
  // Each root field is its own Cypher statement, in the query's order, as it is its own SQL one;
  // a root with no Cypher form is said in its place, and leaves the others theirs.
  const translated = results.some((r) => !!r.compiled_cypher);
  const cypher = results
    .map((r) =>
      r.compiled_cypher ? r.compiled_cypher : `// ${r.root_field}: ${r.cypher_error ?? ""}`.trim(),
    )
    .join(";\n\n");
  return {
    sql: results.map((r) => r.semantic_sql).join(";\n\n"),
    cypher: translated ? cypher : null,
    cypherError: results.map((r) => r.cypher_error).find((e): e is string => !!e) ?? null,
    // The SPARQL endpoint answers one query: a read of several roots is several, opened one by one
    // from the GraphQL.
    sparql: results.length === 1 ? (results[0].compiled_sparql ?? null) : null,
    sparqlWhy:
      results.length !== 1
        ? "roots"
        : results[0].compiled_sparql
          ? null
          : (results[0].sparql_error ?? null),
    roots: results.map((r) => ({ field: r.root_field, apis: r.apis })),
  };
}

/** A view's own Cypher, written when the menu opens: ``key`` names what it writes. */
export interface CypherOf {
  key: string;
  build: () => Promise<string>;
}

export function OpenAsQuery({
  query,
  language,
  focused,
  cypher = null,
  testId,
}: {
  /** The view's query as it runs now; null while there is none (not read yet). */
  query: string | null;
  /** The language ``query`` is written in: GraphQL, compiled to SQL, Cypher and SPARQL when the
   * menu opens; or Cypher (All hops, REQ-2174 amended 2026-11-26), which opens as itself alone.
   * Null with no query. */
  language: QueryLanguage | null;
  /** A focus is set: the view draws a neighbourhood its query does not state. */
  focused: boolean;
  /** The view's own Cypher, which it opens as in place of its GraphQL's compiled Cypher; null for
   * a view with none. */
  cypher?: CypherOf | null;
  testId: string;
}) {
  const { t, i18n } = useTranslation();
  const navigate = useNavigate();
  const { actingRoles } = useAuth();
  const { compileQuery } = useCompileQuery();
  // Compiled when the menu opens, for the query then; a failure is said in place of SQL and Cypher.
  const [compiled, setCompiled] = useState<{
    query: string;
    result: Compiled | null;
    error: string | null;
  } | null>(null);
  const current = compiled !== null && compiled.query === query ? compiled : null;
  // The view's own Cypher, written when the menu opens, for the view then.
  const [written, setWritten] = useState<{
    key: string;
    text: string | null;
    error: string | null;
  } | null>(null);
  const own = cypher !== null && written !== null && written.key === cypher.key ? written : null;
  // A Cypher query (All hops) has no GraphQL or SQL form to open as: it opens as itself, and as
  // its SPARQL.
  const cypherOnly = language === "cypher";
  // The view's own Cypher -- the query itself (All hops), or the one it writes -- as SPARQL,
  // written by the server when the menu opens, for that Cypher.
  const [translated, setTranslated] = useState<{
    cypher: string;
    sparql: string | null;
    error: string | null;
  } | null>(null);
  const saysCypher = cypherOnly || cypher !== null;
  const sourceCypher = cypherOnly ? query : cypher !== null ? (own?.text ?? null) : null;
  const ownSparql =
    sourceCypher !== null && translated !== null && translated.cypher === sourceCypher
      ? translated
      : null;

  const translate = (text: string) => {
    if (actingRoles === null || translated?.cypher === text) return;
    cypherAsSparql(actingRoles, text).then(
      (r) => setTranslated({ cypher: text, ...r }),
      (e: unknown) =>
        setTranslated({
          cypher: text,
          sparql: null,
          error: e instanceof Error ? e.message : String(e),
        }),
    );
  };

  const write = () => {
    if (cypherOnly) {
      if (query !== null) translate(query);
      return;
    }
    if (cypher === null) return;
    if (own) {
      if (own.text !== null) translate(own.text);
      return;
    }
    const { key } = cypher;
    cypher.build().then(
      (text) => {
        setWritten({ key, text, error: null });
        translate(text);
      },
      (e: unknown) =>
        setWritten({ key, text: null, error: e instanceof Error ? e.message : String(e) }),
    );
  };

  const compile = () => {
    if (query === null || language !== "graphql" || actingRoles === null || focused || current)
      return;
    // A graph view opens as a graph: its Cypher is its nodes and relationships, which the frame
    // draws, not its fields.
    compileQuery(actingRoles, query, undefined, false, false, true).then(
      (raw) => setCompiled({ query, result: compiledOf(raw), error: null }),
      (e: unknown) =>
        setCompiled({ query, result: null, error: e instanceof Error ? e.message : String(e) }),
    );
  };

  const unavailable = focused
    ? t("graph3d.openAsQueryFocused")
    : cypherOnly
      ? t("graph3d.openAsQueryCypherOnly")
      : null;
  const sqlWhy =
    unavailable ?? current?.error ?? (current ? null : t("graph3d.openAsQueryCompiling"));
  const cypherWhy = cypherOnly
    ? null
    : cypher !== null
      ? own
        ? own.error
        : t("graph3d.openAsQueryCompiling")
      : (unavailable ??
        current?.error ??
        (current
          ? current.result?.cypher
            ? null
            : (current.result?.cypherError ?? t("graph3d.openAsQueryNoCypher"))
          : t("graph3d.openAsQueryCompiling")));

  // REQ-2136: a view that says its own Cypher opens as its SPARQL wherever it opens as that
  // Cypher: off only while it is written, or with the reason it has none.
  const sparqlWhy = saysCypher
    ? ownSparql
      ? ownSparql.error
      : (own?.error ?? t("graph3d.openAsQueryCompiling"))
    : (unavailable ??
      current?.error ??
      (current
        ? current.result?.sparql
          ? null
          : current.result?.sparqlWhy === "roots"
            ? t("graph3d.openAsQuerySparqlRoots")
            : (current.result?.sparqlWhy ?? t("graph3d.openAsQueryNoSparql"))
        : t("graph3d.openAsQueryCompiling")));

  // ``note``: what an entry that opens says of what it opens as; ``root``: the one root field it
  // opens, where the query has several.
  const item = (
    target: string,
    why: string | null,
    open: () => void,
    { note = null, root = null }: { note?: string | null; root?: string | null } = {},
  ) => {
    const key = root === null ? target : `${target}-${root}`;
    const name = t(`graph3d.openAs_${target}`);
    const entry = (
      <Menu.Item
        key={key}
        disabled={why !== null}
        onClick={open}
        data-testid={`${testId}-open-as-${key}`}
      >
        {root === null ? name : t("graph3d.openAsRoot", { surface: name, root })}
      </Menu.Item>
    );
    const said = why ?? note;
    return said === null ? (
      entry
    ) : (
      <Tip key={key} text={said}>
        <div>{entry}</div>
      </Tip>
    );
  };

  // The read on ``surface``: one entry, or one for each root field of a query of several, since a
  // request on these APIs reads one.
  const apiItems = (surface: ServedSurface) => {
    const roots = current?.result?.roots;
    if (sqlWhy !== null || !roots) return item(surface, sqlWhy, () => {});
    return roots.map(({ field, apis }) => {
      const root = roots.length > 1 ? field : null;
      const served = servedLink(surface, apis);
      if (!("link" in served)) {
        const why = served.clause === null ? served.reason : `${served.clause}: ${served.reason}`;
        return item(surface, why, () => {}, { root });
      }
      const { link, firstPage } = served;
      return item(surface, null, () => navigate(link.to, { state: link.state }), {
        note: firstPage ? firstPageSaid(firstPage, t, i18n.language) : null,
        root,
      });
    });
  };

  return (
    <Menu
      position="bottom-end"
      withinPortal
      transitionProps={{ duration: 0 }}
      onOpen={() => {
        compile();
        write();
      }}
    >
      <Menu.Target>
        <Tip text={t("graph3d.openAsQuery")} named>
          <ActionIcon
            size="input-xs"
            variant="subtle"
            disabled={query === null}
            aria-label={t("graph3d.openAsQuery")}
            data-testid={`${testId}-open-as-query`}
          >
            <ArrowRight size={14} aria-hidden />
          </ActionIcon>
        </Tip>
      </Menu.Target>
      <Menu.Dropdown>
        {item("graphql", unavailable, () => navigate("/query", { state: { query } }))}
        {item("sql", sqlWhy, () =>
          // A fresh SQL Explorer tab, run at once, so the results shown are always this query's.
          navigate("/sql", { state: { sql: current?.result?.sql, autoRun: true } }),
        )}
        {item("cypher", cypherWhy, () =>
          navigate("/graph", {
            state: {
              query: cypherOnly ? query : cypher !== null ? own?.text : current?.result?.cypher,
            },
          }),
        )}
        {item("sparql", sparqlWhy, () =>
          navigate("/sparql", {
            state: { query: saysCypher ? ownSparql?.sparql : current?.result?.sparql },
          }),
        )}
        {APIS.map(apiItems)}
      </Menu.Dropdown>
    </Menu>
  );
}
