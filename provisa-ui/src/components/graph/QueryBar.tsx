// Copyright (c) 2026 Kenneth Stott
// Canary: a7aa0c99-822a-4e7a-ac73-a4faacbe450c
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useState, useRef, useEffect, useCallback, useMemo, type ReactNode } from "react";
import { ActionIcon, useComputedColorScheme } from "@mantine/core";
import { CirclePlus, Play, Trash2 } from "lucide-react";
import { useTranslation } from "react-i18next";
import { useScreenEditor } from "../../mcp/screenState";
import CodeMirror from "@uiw/react-codemirror";
import * as _neo4jCypherMod from "@neo4j-cypher/codemirror";
import "@neo4j-cypher/codemirror/css/cypher-codemirror.css";
/* eslint-disable @typescript-eslint/no-explicit-any -- @neo4j-cypher/codemirror ships no type declarations; its named exports must be destructured from an untyped module */
const { getCypherLanguageExtensions, useAutocompleteExtensions, cypherLinter } =
  _neo4jCypherMod as any;
/* eslint-enable @typescript-eslint/no-explicit-any */
import { oneDark } from "@codemirror/theme-one-dark";
import { EditorView, keymap } from "@codemirror/view";
import { Prec } from "@codemirror/state";
import { CopySymbolButton } from "../CopyButton";
import {
  HOVER_BAR_HOST,
  HOVER_BAR_ICON,
  HoverBar,
  HoverBarButton,
  HoverBarDivider,
} from "../HoverBar";
import type { CypherSchema } from "./graph-schema-types";
import { DEFAULT_QUERY, type GraphLanguage } from "./graph-persistence";
import { sparqlLanguage } from "./sparqlLanguage";
import { Tip } from "../Tip";
import { shortcutAriaKeys, shortcutKeymapKey, shortcutLabel } from "../shortcut/shortcuts";
import { StopButton } from "../StopButton";
import { OutsideDomainsNote } from "../explore/OutsideDomainsNote";
import { outsideDomainsMarks } from "../explore/outsideDomainsMarks";
import { useOutsideNames } from "../../hooks/useQueryDomains";
import { useEditorInsert } from "../../lib/editorInsert";
import type { NamedObject } from "../../lib/queryNames/names";

interface QueryBarProps {
  onRun: (query: string) => void;
  /** A frame's query is running: Stop stands where Run is, and stops it. */
  running?: boolean;
  onStop?: () => void;
  initialQuery?: string;
  onQueryChange: (q: string) => void;
  cypherSchema?: CypherSchema;
  autoImpute: boolean;
  onToggleAutoImpute: () => void;
  /** REQ-2135: Cypher, or SPARQL with its own highlighting and no Cypher aids. */
  language?: GraphLanguage;
  /** REQ-2277: what stands flush at the top of the editor in the same block (SPARQL's endpoint
   * and its prefixes strip). */
  head?: ReactNode;
  /** The objects a query names (REQ-2376): those outside the selected domains are marked. */
  namesOf: (query: string) => readonly NamedObject[];
}

// Polyfill: @neo4j-cypher/codemirror 1.x calls view.newContentVersion() which doesn't exist on current @codemirror/view
const _evProto = EditorView.prototype as unknown as { newContentVersion?: () => number };
if (!_evProto.newContentVersion) {
  let _ver = 0;
  _evProto.newContentVersion = function () {
    return ++_ver;
  };
}

/* eslint-disable-next-line @typescript-eslint/no-explicit-any --
   getCypherLanguageExtensions comes from the untyped @neo4j-cypher/codemirror module and accepts an untyped options object */
const _cypherLangExts = getCypherLanguageExtensions({ cypherLanguage: true } as any);

export function QueryBar({
  onRun,
  running = false,
  onStop,
  initialQuery,
  onQueryChange,
  cypherSchema,
  autoImpute,
  onToggleAutoImpute,
  language = "cypher",
  head,
  namesOf,
}: QueryBarProps) {
  const sparql = language === "sparql";
  const { t } = useTranslation();
  const cmTheme = useComputedColorScheme("light") === "dark" ? oneDark : undefined;
  const [query, setQuery] = useState(initialQuery ?? DEFAULT_QUERY[language]);
  const placeholder = t(sparql ? "queryBar.placeholderSparql" : "queryBar.placeholderCypher");
  // REQ-2115: Polly's read_screen reads the query in the bar from here.
  useScreenEditor(sparql ? "/sparql" : "/graph", { language, text: query, tab: null });
  const outside = useOutsideNames(useMemo(() => namesOf(query), [namesOf, query]));
  const viewRef = useRef<EditorView | null>(null);
  const [focused, setFocused] = useState(false);
  const pendingFocusRef = useRef(false);

  useEffect(() => {
    if (!cypherSchema || !viewRef.current) return;
    try {
      // editorSupportField is included by getCypherLanguageExtensions, but the
      // package ships no type declaration for this CommonJS subpath.
      type CypherStateDefs = {
        editorSupportField: import("@codemirror/state").StateField<{
          setSchema: (s: CypherSchema) => void;
        }>;
      };
      /* eslint-disable @typescript-eslint/no-require-imports -- optional CommonJS subpath resolved at runtime inside try/catch; a static import would throw at module load when the subpath is unavailable */
      const _cypherStateDefs = require("@neo4j-cypher/codemirror/lib/cypher-state-definitions");
      /* eslint-enable @typescript-eslint/no-require-imports */
      const { editorSupportField } = _cypherStateDefs as CypherStateDefs;
      const editorSupport = viewRef.current.state.field(editorSupportField, false);
      if (editorSupport) editorSupport.setSchema(cypherSchema);
    } catch {
      /* subpath not resolved */
    }
  }, [cypherSchema]);

  const handleChange = (val: string) => {
    setQuery(val);
    onQueryChange(val);
  };

  // REQ-2433: a query from Polly's answer, put in at the bar's cursor and not run. Collapsed, the
  // bar keeps where its cursor was left (its end before it was ever opened, or once reformatted or
  // cleared), opens on the insert, and opening puts the cursor back there.
  const caretRef = useRef<{ from: number; to: number } | null>(null);
  const queryRef = useRef(query);
  useEffect(() => {
    queryRef.current = query;
  });
  const insertAtCursor = useCallback(
    (text: string) => {
      const view = viewRef.current;
      if (view?.dom.isConnected) {
        const { from, to } = view.state.selection.main;
        view.dispatch({
          changes: { from, to, insert: text },
          selection: { anchor: from + text.length },
        });
        view.focus();
        return;
      }
      const current = queryRef.current;
      const { from, to } = caretRef.current ?? { from: current.length, to: current.length };
      const next = current.slice(0, from) + text + current.slice(to);
      caretRef.current = { from: from + text.length, to: from + text.length };
      setQuery(next);
      onQueryChange(next);
      setFocused(true);
      pendingFocusRef.current = true;
    },
    [onQueryChange],
  );
  useEditorInsert(sparql ? "/sparql" : "/graph", insertAtCursor);

  const handleClear = () => {
    caretRef.current = null;
    setQuery("");
    onQueryChange("");
  };

  const handleCollapsedClickWithFormat = useCallback(() => {
    // A SPARQL query keeps the lines it was written in.
    const formatted = sparql
      ? query
      : query
          .replace(/\s*\n\s*/g, " ")
          .replace(
            /\s+\b(MATCH|OPTIONAL MATCH|WHERE|WITH|RETURN|ORDER BY|LIMIT|SKIP|UNION ALL|UNION|CREATE|SET|DELETE|DETACH DELETE|MERGE|CALL|UNWIND)\b/gi,
            "\n$1",
          )
          .trimStart();
    if (formatted !== query) {
      // Reformatted, the offsets kept no longer point where they did: the cursor goes to the end.
      caretRef.current = null;
      setQuery(formatted);
      onQueryChange(formatted);
    }
    setFocused(true);
    pendingFocusRef.current = true;
  }, [query, onQueryChange, sparql]);

  return (
    <div className="graph-query-block" data-testid="graph-query-block">
      {head}
      <div className="graph-query-bar">
        <div className="graph-query-prompt">$</div>
        <div className={`graph-query-editor-wrap gf-query-box ${HOVER_BAR_HOST}`}>
          {!focused && (
            <Tip text={query}>
              <div className="gf-header-query-collapsed" onClick={handleCollapsedClickWithFormat}>
                {query ? (
                  query.replace(/\s*\n\s*/g, " ")
                ) : (
                  <span
                    className="gf-header-query-placeholder"
                    data-testid="graph-query-placeholder"
                  >
                    {placeholder}
                  </span>
                )}
              </div>
            </Tip>
          )}
          {focused && (
            <CodeMirror
              className="graph-query-input"
              value={query}
              theme={cmTheme}
              extensions={[
                ...(sparql
                  ? [sparqlLanguage]
                  : [
                      ..._cypherLangExts,
                      cypherLinter({ showErrors: false }),
                      useAutocompleteExtensions,
                    ]),
                EditorView.lineWrapping,
                outsideDomainsMarks(outside, (n) =>
                  t("queryDomains.outside", { names: n.text, domain: n.domains.join(", ") }),
                ),
                Prec.highest(
                  keymap.of([
                    {
                      key: shortcutKeymapKey("run"),
                      run: () => {
                        onRun(query.trim());
                        return true;
                      },
                    },
                    {
                      key: "Enter",
                      run: () => {
                        onRun(query.trim());
                        return true;
                      },
                    },
                  ]),
                ),
              ]}
              onCreateEditor={(view) => {
                viewRef.current = view;
                const end = view.state.doc.length;
                const { from, to } = caretRef.current ?? { from: end, to: end };
                view.dispatch({
                  selection: { anchor: Math.min(from, end), head: Math.min(to, end) },
                });
                if (pendingFocusRef.current) {
                  pendingFocusRef.current = false;
                  view.focus();
                }
              }}
              onUpdate={(vu) => {
                if (vu.selectionSet || vu.docChanged) {
                  const { from, to } = vu.state.selection.main;
                  caretRef.current = { from, to };
                }
                if (vu.focusChanged && !vu.view.hasFocus) setFocused(false);
              }}
              onChange={handleChange}
              basicSetup={{
                lineNumbers: false,
                foldGutter: false,
                highlightActiveLine: false,
                completionKeymap: false,
              }}
              placeholder={placeholder}
            />
          )}
          <HoverBar testId="graph-query-actions">
            <CopySymbolButton text={query} title={t("graphFrame.copyQuery")} />
            <HoverBarDivider />
            <HoverBarButton
              label={t("queryBar.clear")}
              icon={<Trash2 size={HOVER_BAR_ICON} aria-hidden />}
              testId="clear-query-button"
              onClick={handleClear}
            />
          </HoverBar>
        </div>
        {/* Imputing relationships between drawn nodes is Cypher's. */}
        {!sparql && (
          <Tip text={t(autoImpute ? "queryBar.autoImputeOn" : "queryBar.autoImputeOff")} named>
            <ActionIcon
              className={`gf-icon-btn${autoImpute ? " gf-icon-btn--on" : ""}`}
              variant={autoImpute ? "light" : "subtle"}
              aria-label={t(autoImpute ? "queryBar.autoImputeOn" : "queryBar.autoImputeOff")}
              aria-pressed={autoImpute}
              onClick={onToggleAutoImpute}
              style={{ marginInlineEnd: 4, alignSelf: "stretch", height: "auto", width: 38 }}
            >
              <CirclePlus size={16} aria-hidden />
            </ActionIcon>
          </Tip>
        )}
        {running && onStop ? (
          <div className="graph-stop-slot">
            <StopButton onClick={onStop} tip={t("common.stopQuery")} testId="graph-stop-btn" />
          </div>
        ) : (
          <Tip text={t("queryBar.run", { keys: shortcutLabel("run") })} named>
            <ActionIcon
              data-changes="true"
              className="graph-run-btn"
              aria-label={t("queryBar.run", { keys: shortcutLabel("run") })}
              aria-keyshortcuts={shortcutAriaKeys("run")}
              onClick={() => onRun(query.trim())}
              style={{ alignSelf: "stretch", height: "auto" }}
            >
              <Play size={16} aria-hidden />
            </ActionIcon>
          </Tip>
        )}
      </div>
      <OutsideDomainsNote names={outside} error={null} />
    </div>
  );
}
