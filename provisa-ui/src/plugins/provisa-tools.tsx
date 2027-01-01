// Copyright (c) 2026 Kenneth Stott
// Canary: 3d5a7b43-b047-43fa-ac78-3dd559a8b6cc
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

/* eslint-disable react-refresh/only-export-components -- GraphiQL plugin entry module: the sole export is the provisaToolsPlugin factory (returns a plugin descriptor, not a component); the SqlPanel/CombinedSqlPanel/ProvisaToolsContent components are internal to the plugin and intentionally co-located. Fast-refresh DX is not a correctness concern here. */

/**
 * GraphiQL plugin: Provisa Tools
 *
 * Adds View SQL, Submit for Approval,
 * inside GraphiQL's plugin panel.
 */

import { useState, useCallback, useEffect, useRef, useMemo } from "react";
import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { parseJSONC, useOperationsEditorState, useVariablesEditorState } from "@graphiql/react";
import { useCompileQuery } from "../hooks/useAdminQueries";
import type { CompileResult } from "../api/admin";
import { format as formatSql } from "sql-formatter";
import type { GraphiQLPlugin } from "@graphiql/react";
import CodeMirror from "@uiw/react-codemirror";
import { semanticSql } from "../components/semanticSql";
import * as _neo4jCypherMod from "@neo4j-cypher/codemirror";
import "@neo4j-cypher/codemirror/css/cypher-codemirror.css";
import { getStored, setStored } from "../lib/browserStorage";
/* eslint-disable @typescript-eslint/no-explicit-any -- @neo4j-cypher/codemirror ships no type declarations; its named exports must be destructured from an untyped module */
const { getCypherLanguageExtensions: _getToolsCypherExts, cypherLinter: _toolsCypherLinter } =
  _neo4jCypherMod as any;
/* eslint-enable @typescript-eslint/no-explicit-any */
const _toolsCypherLangExts = _getToolsCypherExts({ cypherLanguage: true });
import { oneDark } from "@codemirror/theme-one-dark";
import { useMantineColorScheme } from "@mantine/core";
import { EditorView } from "@codemirror/view";
import { Tip } from "../components/Tip";
import { GLYPH } from "../components/relationships/queryGlyphs";
import { firstPageSaid, servedLink, type ServedRequests } from "../pages/sql/convertLinks";

/** REQ-062: each API a query opens on, and its name there. REST is opened in its OpenAPI docs. */
const SEE_IT_IN = [
  ["grpc", "relationshipRow.queryLinks.surfaces.grpc"],
  ["jsonapi", "relationshipRow.queryLinks.surfaces.jsonapi"],
  ["rest", "queryPage.openApi"],
] as const;

/** One root field as the same read on each API: a link that opens it there and runs it, or what
 * of the query that API has no request for. */
function SeeItIn({ apis }: { apis: ServedRequests }) {
  const { t, i18n } = useTranslation();
  const navigate = useNavigate();
  return (
    <div className="provisa-tools-see-it-in" data-testid="provisa-tools-see-it-in">
      {SEE_IT_IN.map(([surface, nameKey]) => {
        const name = t(nameKey);
        const served = servedLink(surface, apis);
        if (!("link" in served)) {
          return (
            <div key={surface} data-testid={`see-it-in-none-${surface}`}>
              {t(served.clause === null ? "sqlConvert.none" : "sqlConvert.noEquivalent", {
                surface: name,
              })}{" "}
              {served.clause !== null && <code>{served.clause}</code>} {served.reason}
            </div>
          );
        }
        return (
          <div key={surface}>
            <button
              type="button"
              className="provisa-tools-see-it-in-link"
              data-testid={`see-it-in-${surface}`}
              onClick={() => navigate(served.link.to, { state: served.link.state })}
            >
              {GLYPH[surface]}
              {t("queryPage.seeItIn", { surface: name })}
            </button>
            {served.firstPage && (
              <div className="provisa-tools-reason">
                {firstPageSaid(served.firstPage, t, i18n.language)}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}

function SqlPanel({
  compiled,
  hideSql,
  aggregated,
  onFlatSqlChange,
}: {
  compiled: CompileResult;
  hideSql?: boolean;
  aggregated?: boolean;
  onFlatSqlChange?: (v: boolean) => void;
}) {
  const [copied, setCopied] = useState(false);
  const [sqlExpanded, setSqlExpanded] = useState(true);
  const [aliasesExpanded, setAliasesExpanded] = useState(false);
  const navigate = useNavigate();
  const sqlExtensions = useMemo(() => [semanticSql(), EditorView.lineWrapping], []);
  const rawSql = compiled.semantic_sql ?? compiled.sql;
  const cmTheme = useMantineColorScheme().colorScheme === "dark" ? oneDark : undefined;
  const sqlLabel = "Semantic SQL";
  let formatted: string;
  try {
    formatted = formatSql(rawSql, {
      language: "postgresql",
      tabWidth: 2,
      keywordCase: "upper",
    });
  } catch {
    formatted = rawSql;
  }

  const handleCopy = useCallback(() => {
    navigator.clipboard.writeText(formatted).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    });
  }, [formatted]);

  const isCasingOnly = (a: string, b: string) =>
    a.toLowerCase().replace(/_/g, "") === b.toLowerCase().replace(/_/g, "");

  const isAliased =
    compiled.root_field &&
    compiled.canonical_field &&
    compiled.root_field !== compiled.canonical_field;
  const isSignificantAlias =
    isAliased && !isCasingOnly(compiled.root_field, compiled.canonical_field);
  const hasColumnAliases = compiled.column_aliases?.length > 0;
  const hasSignificantColumnAliases =
    compiled.column_aliases?.some(
      (a: { column: string; field_name: string }) => !isCasingOnly(a.column, a.field_name),
    ) ?? false;

  return (
    <div className="provisa-tools-sql">
      <div className="provisa-tools-meta">
        {compiled.root_field && (
          <div>
            <strong>Table:</strong>{" "}
            {compiled.root_field.includes("__")
              ? compiled.root_field.split("__").slice(1).join("__")
              : compiled.root_field}
            {isAliased && (
              <span className="provisa-tools-alias">
                {" "}
                (alias for <em>{compiled.canonical_field}</em>)
              </span>
            )}
          </div>
        )}
        {(isSignificantAlias || hasSignificantColumnAliases) && (
          <div className="provisa-tools-alias-warn">
            Warning: alias adds semantic complexity — not recommended for registered tables.
          </div>
        )}
        {hasColumnAliases && (
          <div className="provisa-tools-column-aliases">
            <div
              className="provisa-tools-expandable"
              style={{
                display: "flex",
                justifyContent: "space-between",
                alignItems: "center",
                cursor: "pointer",
              }}
              onClick={() => setAliasesExpanded((v) => !v)}
            >
              <strong>Column Aliases</strong>
              <span className="provisa-tools-chevron">{aliasesExpanded ? "▾" : "▸"}</span>
            </div>
            {aliasesExpanded && (
              <ul style={{ margin: "4px 0 0 0", paddingInlineStart: 16, listStyle: "none" }}>
                {compiled.column_aliases.map((a: { column: string; field_name: string }) => (
                  <li key={a.column}>
                    {a.column} → {a.field_name}
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
        <div>
          <strong>Route:</strong> {compiled.route === "virtual" ? "federated" : compiled.route}
        </div>
        {compiled.route_reason && !compiled.route_reason.startsWith("steward override") && (
          <div className="provisa-tools-reason">{compiled.route_reason}</div>
        )}
        <div>
          <strong>Sources:</strong> {compiled.sources.join(", ")}
        </div>
      </div>
      <SeeItIn apis={compiled.apis} />
      {compiled.warnings && compiled.warnings.length > 0 && (
        <div className="provisa-tools-warnings">
          <span className="provisa-tools-label">Warnings</span>
          <ul className="provisa-tools-warnings-list">
            {compiled.warnings.map((w, i) => (
              <li key={i}>{w}</li>
            ))}
          </ul>
        </div>
      )}
      {compiled.optimizations &&
        compiled.optimizations.filter((o) => !o.startsWith("route-override")).length > 0 && (
          <div className="provisa-tools-optimizations">
            <span className="provisa-tools-label">Optimizations</span>
            <ul className="provisa-tools-optimizations-list">
              {compiled.optimizations
                .filter((o) => !o.startsWith("route-override"))
                .map((opt, i) => (
                  <li key={i}>{opt}</li>
                ))}
            </ul>
          </div>
        )}
      {!hideSql && (
        <>
          <div
            className="provisa-tools-code-header provisa-tools-expandable"
            onClick={() => setSqlExpanded((v) => !v)}
          >
            <span style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <span className="provisa-tools-label">{sqlLabel}</span>
              {onFlatSqlChange && (
                <label className="provisa-tools-option" onClick={(e) => e.stopPropagation()}>
                  <input
                    type="checkbox"
                    checked={aggregated ?? false}
                    onChange={(e) => onFlatSqlChange(e.target.checked)}
                  />
                  GraphQL-Shape (Aggregated)
                </label>
              )}
            </span>
            <span style={{ display: "flex", alignItems: "center", gap: 4 }}>
              <Tip text="Copy SQL">
                <button
                  className="provisa-tools-copy"
                  onClick={(e) => {
                    e.stopPropagation();
                    handleCopy();
                  }}
                >
                  {copied ? (
                    <svg
                      viewBox="0 0 24 24"
                      width="14"
                      height="14"
                      fill="none"
                      stroke="currentColor"
                      strokeWidth="2"
                    >
                      <polyline points="20 6 9 17 4 12" />
                    </svg>
                  ) : (
                    <svg
                      viewBox="0 0 24 24"
                      width="14"
                      height="14"
                      fill="none"
                      stroke="currentColor"
                      strokeWidth="2"
                    >
                      <rect x="9" y="9" width="13" height="13" rx="2" />
                      <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
                    </svg>
                  )}
                </button>
              </Tip>
              <Tip text="Open in SQL" named>
                <button
                  className="provisa-tools-copy"
                  onClick={(e) => {
                    e.stopPropagation();
                    navigate("/sql", { state: { sql: formatted, autoRun: true } });
                  }}
                  aria-label="Open in SQL"
                >
                  <svg
                    viewBox="0 0 24 24"
                    width="14"
                    height="14"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="2"
                  >
                    <line x1="5" y1="12" x2="19" y2="12" />
                    <polyline points="12 5 19 12 12 19" />
                  </svg>
                </button>
              </Tip>
              <span className="provisa-tools-chevron">{sqlExpanded ? "▾" : "▸"}</span>
            </span>
          </div>
          {sqlExpanded && (
            <>
              <CodeMirror
                value={formatted}
                extensions={sqlExtensions}
                theme={cmTheme}
                editable={false}
                basicSetup={{ lineNumbers: false, foldGutter: true }}
                className="provisa-tools-code"
              />
              {(compiled.params?.length ?? 0) > 0 && (
                <div className="provisa-tools-params">
                  <strong>Params:</strong> {JSON.stringify(compiled.params)}
                </div>
              )}
            </>
          )}
        </>
      )}
    </div>
  );
}

function CombinedSqlPanel({
  compiledList,
  aggregated,
  onFlatSqlChange,
}: {
  compiledList: CompileResult[];
  aggregated?: boolean;
  onFlatSqlChange?: (v: boolean) => void;
}) {
  const [copied, setCopied] = useState(false);
  const [sqlExpanded, setSqlExpanded] = useState(true);
  const navigate = useNavigate();
  const sqlExtensions = useMemo(() => [semanticSql(), EditorView.lineWrapping], []);
  const cmTheme = useMantineColorScheme().colorScheme === "dark" ? oneDark : undefined;
  const combined = compiledList
    .map((c) => {
      const raw = c.semantic_sql ?? c.sql;
      try {
        return formatSql(raw, { language: "postgresql", tabWidth: 2, keywordCase: "upper" });
      } catch {
        return raw;
      }
    })
    .join(";\n\n");

  const handleCopy = useCallback(() => {
    navigator.clipboard.writeText(combined).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    });
  }, [combined]);

  return (
    <div className="provisa-tools-sql">
      <div
        className="provisa-tools-code-header provisa-tools-expandable"
        onClick={() => setSqlExpanded((v) => !v)}
      >
        <span style={{ display: "flex", alignItems: "center", gap: 8 }}>
          <span className="provisa-tools-label">Semantic SQL</span>
          {onFlatSqlChange && (
            <label className="provisa-tools-option" onClick={(e) => e.stopPropagation()}>
              <input
                type="checkbox"
                checked={aggregated ?? false}
                onChange={(e) => onFlatSqlChange(e.target.checked)}
              />
              GraphQL-Shape (Aggregated)
            </label>
          )}
        </span>
        <span style={{ display: "flex", alignItems: "center", gap: 4 }}>
          <Tip text="Copy SQL">
            <button
              className="provisa-tools-copy"
              onClick={(e) => {
                e.stopPropagation();
                handleCopy();
              }}
            >
              {copied ? (
                <svg
                  viewBox="0 0 24 24"
                  width="14"
                  height="14"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                >
                  <polyline points="20 6 9 17 4 12" />
                </svg>
              ) : (
                <svg
                  viewBox="0 0 24 24"
                  width="14"
                  height="14"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                >
                  <rect x="9" y="9" width="13" height="13" rx="2" />
                  <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
                </svg>
              )}
            </button>
          </Tip>
          {/* The whole query's semantic SQL, opened on the SQL page, as the Cypher panel opens
              its Cypher on the Graph page. */}
          <Tip text="Open in SQL" named>
            <button
              className="provisa-tools-copy"
              onClick={(e) => {
                e.stopPropagation();
                navigate("/sql", { state: { sql: combined, autoRun: true } });
              }}
              aria-label="Open in SQL"
              data-testid="provisa-tools-open-sql"
            >
              <svg
                viewBox="0 0 24 24"
                width="14"
                height="14"
                fill="none"
                stroke="currentColor"
                strokeWidth="2"
              >
                <line x1="5" y1="12" x2="19" y2="12" />
                <polyline points="12 5 19 12 12 19" />
              </svg>
            </button>
          </Tip>
          <span className="provisa-tools-chevron">{sqlExpanded ? "▾" : "▸"}</span>
        </span>
      </div>
      {sqlExpanded && (
        <CodeMirror
          value={combined}
          extensions={sqlExtensions}
          theme={cmTheme}
          editable={false}
          basicSetup={{ lineNumbers: false, foldGutter: true }}
          className="provisa-tools-code"
        />
      )}
    </div>
  );
}

function ProvisaToolsContent({ roleId }: { roleId: string }) {
  const [query] = useOperationsEditorState();
  const [variables] = useVariablesEditorState();
  const cmTheme = useMantineColorScheme().colorScheme === "dark" ? oneDark : undefined;
  const [compiled, setCompiled] = useState<CompileResult[] | null>(null);
  const [cypherQuery, setCypherQuery] = useState("");
  const [cypherError, setCypherError] = useState<string | null>(null);
  const [cypherCopied, setCypherCopied] = useState(false);
  const [cypherExpanded, setCypherExpanded] = useState(true);
  const [aggregatedSql, setAggregatedSql] = useState(
    () => getStored("provisa-tools:aggregatedSql") !== "false",
  );
  const [aggregatedCypher, setAggregatedCypher] = useState(
    () => getStored("provisa-tools:aggregatedCypher") !== "false",
  );
  const [includeFields, setIncludeFields] = useState(
    () => getStored("provisa-tools:includeFields") === "true",
  );
  const navigate = useNavigate();
  const { compileQuery } = useCompileQuery();

  const onAggregatedSqlChange = useCallback((v: boolean) => {
    setStored("provisa-tools:aggregatedSql", String(v));
    setAggregatedSql(v);
  }, []);
  const onAggregatedCypherChange = useCallback((v: boolean) => {
    setStored("provisa-tools:aggregatedCypher", String(v));
    setAggregatedCypher(v);
  }, []);
  const onIncludeFieldsChange = useCallback((v: boolean) => {
    setStored("provisa-tools:includeFields", String(v));
    setIncludeFields(v);
  }, []);

  const cypherExtensions = useMemo(
    () => [
      ..._toolsCypherLangExts,
      _toolsCypherLinter({ showErrors: false }),
      EditorView.lineWrapping,
    ],
    [],
  );

  const debounceRef = useRef<ReturnType<typeof setTimeout>>(undefined);
  useEffect(() => {
    if (!query.trim()) {
      /* eslint-disable-next-line react-hooks/set-state-in-effect --
         clear async compile result (cannot be pure-derived; it is the output of the compileQuery API call) when the source query becomes empty */
      setCompiled(null);
      return;
    }
    clearTimeout(debounceRef.current);
    debounceRef.current = setTimeout(async () => {
      try {
        const raw = await compileQuery(
          roleId,
          query,
          variables.trim() ? parseJSONC(variables) : undefined,
          !aggregatedSql,
          includeFields ? !aggregatedCypher : false,
          !includeFields,
        );
        // Normalize: single result or multi-root { queries: [...] }
        const results: CompileResult[] = Array.isArray(raw)
          ? raw
          : "queries" in raw
            ? raw.queries
            : [raw];
        setCompiled(results);
        // Each root field is its own Cypher statement, in the query's order; a root with no
        // Cypher form is said in its place and leaves the others theirs.
        const translated = results.some((r) => !!r.compiled_cypher);
        const cypherParts = results.map((r) =>
          r.compiled_cypher
            ? r.compiled_cypher
            : `// ${r.root_field}: ${r.cypher_error ?? ""}`.trim(),
        );
        setCypherQuery(translated ? cypherParts.join(";\n\n") : "");
        const cerr = results.map((r) => r.cypher_error).find((e) => e) ?? null;
        setCypherError(translated ? null : cerr);
      } catch {
        setCompiled(null);
      }
    }, 600);
    return () => clearTimeout(debounceRef.current);
  }, [roleId, query, variables, aggregatedSql, aggregatedCypher, includeFields, compileQuery]);

  return (
    <div className="provisa-tools">
      {compiled && compiled.length === 1 && (
        <SqlPanel
          compiled={compiled[0]}
          aggregated={aggregatedSql}
          onFlatSqlChange={onAggregatedSqlChange}
        />
      )}
      {compiled && compiled.length > 1 && (
        <>
          {compiled.map((c, i) => (
            <SqlPanel key={c.root_field ?? i} compiled={c} hideSql />
          ))}
          <CombinedSqlPanel
            compiledList={compiled}
            aggregated={aggregatedSql}
            onFlatSqlChange={onAggregatedSqlChange}
          />
        </>
      )}
      {(cypherQuery || cypherError) &&
        (() => {
          const displayedCypher = cypherQuery;
          return (
            <div className="provisa-tools-cypher">
              <div
                className="provisa-tools-code-header provisa-tools-expandable"
                onClick={() => setCypherExpanded((v) => !v)}
              >
                <span style={{ display: "flex", alignItems: "center", gap: 8 }}>
                  <span className="provisa-tools-label">Cypher</span>
                  <label className="provisa-tools-option" onClick={(e) => e.stopPropagation()}>
                    <input
                      type="checkbox"
                      checked={includeFields}
                      onChange={(e) => onIncludeFieldsChange(e.target.checked)}
                    />
                    Include fields
                  </label>
                  {includeFields && (
                    <label className="provisa-tools-option" onClick={(e) => e.stopPropagation()}>
                      <input
                        type="checkbox"
                        checked={aggregatedCypher}
                        onChange={(e) => onAggregatedCypherChange(e.target.checked)}
                      />
                      GraphQL-Shape (Aggregated)
                    </label>
                  )}
                </span>
                <span style={{ display: "flex", alignItems: "center", gap: 4 }}>
                  {cypherQuery && (
                    <>
                      <Tip text="Copy Cypher">
                        <button
                          className="provisa-tools-copy"
                          onClick={(e) => {
                            e.stopPropagation();
                            navigator.clipboard.writeText(displayedCypher).then(() => {
                              setCypherCopied(true);
                              setTimeout(() => setCypherCopied(false), 2000);
                            });
                          }}
                        >
                          {cypherCopied ? (
                            <svg
                              viewBox="0 0 24 24"
                              width="14"
                              height="14"
                              fill="none"
                              stroke="currentColor"
                              strokeWidth="2"
                            >
                              <polyline points="20 6 9 17 4 12" />
                            </svg>
                          ) : (
                            <svg
                              viewBox="0 0 24 24"
                              width="14"
                              height="14"
                              fill="none"
                              stroke="currentColor"
                              strokeWidth="2"
                            >
                              <rect x="9" y="9" width="13" height="13" rx="2" />
                              <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
                            </svg>
                          )}
                        </button>
                      </Tip>
                      <Tip text="Open in Graph" named>
                        <button
                          className="provisa-tools-copy"
                          onClick={(e) => {
                            e.stopPropagation();
                            setStored("provisa.graph.pending_query", displayedCypher);
                            navigate("/graph");
                          }}
                          aria-label="Open in Graph"
                        >
                          <svg
                            viewBox="0 0 24 24"
                            width="14"
                            height="14"
                            fill="none"
                            stroke="currentColor"
                            strokeWidth="2"
                          >
                            <line x1="5" y1="12" x2="19" y2="12" />
                            <polyline points="12 5 19 12 12 19" />
                          </svg>
                        </button>
                      </Tip>
                    </>
                  )}
                  <span className="provisa-tools-chevron">{cypherExpanded ? "▾" : "▸"}</span>
                </span>
              </div>
              {cypherExpanded && cypherQuery && (
                <CodeMirror
                  value={displayedCypher}
                  extensions={cypherExtensions}
                  theme={cmTheme}
                  editable={false}
                  basicSetup={{ lineNumbers: false, foldGutter: true }}
                  className="provisa-tools-cypher-editor"
                />
              )}
              {cypherExpanded && cypherError && !cypherQuery && (
                <div className="provisa-tools-cypher-error">{cypherError}</div>
              )}
            </div>
          );
        })()}
    </div>
  );
}

export function provisaToolsPlugin(roleId: string): GraphiQLPlugin {
  return {
    title: "Provisa",
    icon: () => (
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
        <path d="M12 2L2 7l10 5 10-5-10-5z" />
        <path d="M2 17l10 5 10-5" />
        <path d="M2 12l10 5 10-5" />
      </svg>
    ),
    content: () => <ProvisaToolsContent roleId={roleId} />,
  };
}
