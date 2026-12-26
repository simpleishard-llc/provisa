// Copyright (c) 2026 Kenneth Stott
// Canary: 1503ef2a-d423-4c73-988d-760f154fe381
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import React, { useMemo, useState } from "react";
import { ActionIcon, ScrollArea, Text, UnstyledButton } from "@mantine/core";
import { ChevronRight, ChevronDown, Table2, Columns3, Info, Sigma } from "lucide-react";
import { useTranslation } from "react-i18next";
import { groupModelingTables } from "./sqlHelpers";
import { columnSqlRef, servedSqlRef } from "../../naming";
import { DOMAIN_PAGE_SIZE } from "./types";
import type { TopTab } from "./types";
import type { Domain, Metric } from "../../types/admin";
import type { ListedTable } from "../../types/admin";
import { Tip } from "../../components/Tip";
import { SplitHandle } from "../../components/list/SplitHandle";
import { useResizableSize } from "../../hooks/useResizableSize";

interface SchemaBrowserProps {
  sidebarOpen: boolean;
  setSidebarOpen: React.Dispatch<React.SetStateAction<boolean>>;
  domainGroups: Record<string, ListedTable[]>;
  domainMap: Record<string, Domain>;
  expandedDomains: Set<string>;
  expandedTables: Set<string>;
  domainPages: Record<string, number>;
  topTab: TopTab;
  insertAtCursor: (text: string) => void;
  toggleDomain: (d: string) => void;
  toggleTable: (t: string) => void;
  setDomainPages: React.Dispatch<React.SetStateAction<Record<string, number>>>;
  metrics: Metric[]; // REQ-1322
  // REQ-1322: source for the Facts/Dimensions groups. REQ-1723: the caller pre-filters this (and
  // `metrics` below) to the checked domains — the same set the SCHEMA tree below is built from.
  tables: ListedTable[];
}

// REQ-1322: a compact table row inside the Facts/Dimensions modeling groups.
// Tables also stay in their domain groups — these rows only insert/drag.
function ModelingTableRow({
  tbl,
  topTab,
  insertAtCursor,
  group,
}: {
  tbl: ListedTable;
  topTab: TopTab;
  insertAtCursor: (text: string) => void;
  group: string;
}) {
  const { t } = useTranslation();
  // REQ-2361: the name the server's names table gives the table; a table it does not name is
  // not served, so there is nothing to insert.
  const ref = servedSqlRef(tbl);
  return (
    <Tip
      text={
        topTab === "canvas"
          ? t("schemaBrowser.dragToCanvas")
          : t("schemaBrowser.insertTableReference")
      }
      named
    >
      <UnstyledButton
        onClick={() => ref !== null && insertAtCursor(ref)}
        draggable={topTab === "canvas"}
        onDragStart={
          topTab === "canvas" ? (e) => e.dataTransfer.setData("tableId", String(tbl.id)) : undefined
        }
        data-testid={`schema-${group}-table-${tbl.tableName}`}
        aria-label={
          topTab === "canvas"
            ? t("schemaBrowser.dragToCanvas")
            : t("schemaBrowser.insertTableReference")
        }
        style={{
          width: "100%",
          textAlign: "left",
          cursor: topTab === "canvas" ? "grab" : "pointer",
          padding: "0.18rem 0.5rem 0.18rem 1.5rem",
          display: "flex",
          alignItems: "center",
          gap: "0.3rem",
          color: "var(--text)",
          fontSize: "0.75rem",
        }}
      >
        <Table2 size={9} aria-hidden style={{ flexShrink: 0, color: "var(--primary)" }} />
        <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
          {tbl.alias || tbl.tableName}
        </span>
      </UnstyledButton>
    </Tip>
  );
}

// Schemas and the tables under each list alphabetically, case-insensitive, by the displayed name.
// Display-only: the server order is untouched, and columns keep their declared order.
const byDisplayName = (a: string, b: string) =>
  a.localeCompare(b, undefined, { sensitivity: "base" });

export function SchemaBrowser({
  sidebarOpen,
  setSidebarOpen,
  domainGroups,
  domainMap,
  expandedDomains,
  expandedTables,
  domainPages,
  topTab,
  insertAtCursor,
  toggleDomain,
  toggleTable,
  setDomainPages,
  metrics,
  tables,
}: SchemaBrowserProps) {
  const { t } = useTranslation();
  // REQ-1322: role-aware top-level groups (Metrics / Facts / Dimensions).
  const { facts, dimensions } = useMemo(() => groupModelingTables(tables), [tables]);
  const sortedDomainGroups = useMemo(
    () =>
      Object.entries(domainGroups)
        .sort(([a], [b]) => byDisplayName(a, b))
        .map(([domain, domainTables]): [string, ListedTable[]] => [
          domain,
          [...domainTables].sort((a, b) =>
            byDisplayName(a.alias || a.tableName, b.alias || b.tableName),
          ),
        ]),
    [domainGroups],
  );
  const [openGroups, setOpenGroups] = useState<Set<string>>(new Set(["metrics"]));
  const toggleGroup = (g: string) =>
    setOpenGroups((prev) => {
      const next = new Set(prev);
      if (next.has(g)) next.delete(g);
      else next.add(g);
      return next;
    });
  // REQ-2277: the tree's width is dragged at its right edge and kept per viewer.
  const {
    ref: paneRef,
    size: paneWidth,
    startResize,
    onHandleKeyDown,
  } = useResizableSize<HTMLDivElement>("provisa.sql.schemaWidth", {
    initial: 240,
    min: 160,
    max: 640,
    edge: "right",
  });
  const modelingGroups: { id: "metrics" | "facts" | "dimensions"; label: string }[] = [
    { id: "metrics", label: t("schemaBrowser.groupMetrics") },
    { id: "facts", label: t("schemaBrowser.groupFacts") },
    { id: "dimensions", label: t("schemaBrowser.groupDimensions") },
  ];
  return (
    <div
      style={{
        display: "flex",
        flexShrink: 0,
        borderInlineEnd: sidebarOpen ? undefined : "1px solid var(--border)",
        position: "relative",
      }}
      data-testid="sql-schema-side"
    >
      <Tip
        text={sidebarOpen ? t("schemaBrowser.collapsePanel") : t("schemaBrowser.expandPanel")}
        named
      >
        <ActionIcon
          onClick={() => setSidebarOpen((v) => !v)}
          aria-label={
            sidebarOpen ? t("schemaBrowser.collapsePanel") : t("schemaBrowser.expandPanel")
          }
          data-testid="schema-browser-toggle"
          variant="default"
          radius={0}
          style={{
            position: "absolute",
            insetInlineEnd: -13,
            top: "50%",
            transform: "translateY(-50%)",
            // Under the splitter (z-index 2, explore.css): the splitter's grab area reaches 5px past
            // the pane's edge, over the tab's inner edge, and must win there so the divider drags
            // at its middle; the rest of the tab still toggles (REQ-2277).
            zIndex: 1,
            width: 13,
            height: 40,
            // ActionIcon's own min-width/min-height (28px) would pull the tab back over the tree
            // and cover the splitter's middle (REQ-2277).
            minWidth: 0,
            minHeight: 0,
            background: "var(--surface)",
            border: "1px solid var(--border)",
            borderInlineStart: "none",
            borderRadius: "0 4px 4px 0",
            color: "var(--text-muted)",
            fontSize: "0.55rem",
          }}
        >
          {sidebarOpen ? "‹" : "›"}
        </ActionIcon>
      </Tip>

      <div
        ref={paneRef}
        style={{
          width: sidebarOpen ? paneWidth : 0,
          overflow: "hidden",
          background: "var(--bg)",
        }}
      >
        <ScrollArea style={{ width: paneWidth, height: "100%" }} type="auto" offsetScrollbars>
          <div style={{ padding: "0.5rem 0" }}>
            {/* REQ-1322: Metrics / Facts / Dimensions modeling groups */}
            {modelingGroups.map(({ id, label }) => {
              const open = openGroups.has(id);
              const empty =
                id === "metrics"
                  ? metrics.length === 0
                  : id === "facts"
                    ? facts.length === 0
                    : dimensions.length === 0;
              return (
                <div key={id}>
                  <UnstyledButton
                    onClick={() => toggleGroup(id)}
                    aria-expanded={open}
                    data-testid={`schema-group-${id}`}
                    style={{
                      width: "100%",
                      textAlign: "left",
                      padding: "0.2rem 0.75rem",
                      display: "flex",
                      alignItems: "center",
                      gap: "0.25rem",
                      color: "var(--accent)",
                      fontSize: "0.7rem",
                      fontWeight: 700,
                      letterSpacing: "0.05em",
                      textTransform: "uppercase",
                    }}
                  >
                    {open ? <ChevronDown size={10} /> : <ChevronRight size={10} />}
                    <span style={{ flex: 1 }}>{label}</span>
                  </UnstyledButton>
                  {open && empty && (
                    <Text
                      component="div"
                      style={{
                        padding: "0.1rem 0.75rem 0.2rem 1.5rem",
                        fontSize: "0.7rem",
                        color: "var(--text-muted)",
                        opacity: 0.6,
                      }}
                    >
                      {t("schemaBrowser.groupEmpty")}
                    </Text>
                  )}
                  {open &&
                    id === "metrics" &&
                    metrics.map((m) => (
                      <div key={m.name} style={{ display: "flex", alignItems: "center" }}>
                        <Tip
                          text={
                            topTab === "canvas"
                              ? t("schemaBrowser.dragMetricToCanvas")
                              : t("schemaBrowser.insertMetricQuery")
                          }
                          named
                        >
                          <UnstyledButton
                            onClick={() => insertAtCursor(`SELECT value FROM metrics.${m.name}`)}
                            draggable={topTab === "canvas"}
                            onDragStart={
                              topTab === "canvas"
                                ? (e) => e.dataTransfer.setData("metricName", m.name)
                                : undefined
                            }
                            data-testid={`schema-metric-${m.name}`}
                            aria-label={
                              topTab === "canvas"
                                ? t("schemaBrowser.dragMetricToCanvas")
                                : t("schemaBrowser.insertMetricQuery")
                            }
                            style={{
                              flex: 1,
                              minWidth: 0,
                              textAlign: "left",
                              cursor: topTab === "canvas" ? "grab" : "pointer",
                              padding: "0.18rem 0 0.18rem 1.5rem",
                              display: "flex",
                              alignItems: "center",
                              gap: "0.3rem",
                              color: "var(--text)",
                              fontSize: "0.75rem",
                            }}
                          >
                            <Sigma
                              size={9}
                              aria-hidden
                              style={{ flexShrink: 0, color: "var(--accent)" }}
                            />
                            <span
                              style={{
                                overflow: "hidden",
                                textOverflow: "ellipsis",
                                whiteSpace: "nowrap",
                              }}
                            >
                              {m.name}
                            </span>
                          </UnstyledButton>
                        </Tip>
                        {m.description && (
                          <Tip text={m.description}>
                            <Info
                              size={10}
                              aria-hidden
                              style={{
                                flexShrink: 0,
                                marginInlineEnd: "0.35rem",
                                color: "var(--accent)",
                                opacity: 0.7,
                              }}
                            />
                          </Tip>
                        )}
                      </div>
                    ))}
                  {open &&
                    id === "facts" &&
                    facts.map((tbl) => (
                      <ModelingTableRow
                        key={tbl.tableName}
                        tbl={tbl}
                        topTab={topTab}
                        insertAtCursor={insertAtCursor}
                        group="fact"
                      />
                    ))}
                  {open &&
                    id === "dimensions" &&
                    dimensions.map((tbl) => (
                      <ModelingTableRow
                        key={tbl.tableName}
                        tbl={tbl}
                        topTab={topTab}
                        insertAtCursor={insertAtCursor}
                        group="dimension"
                      />
                    ))}
                </div>
              );
            })}
            <Text
              component="div"
              style={{
                padding: "0.4rem 0.75rem 0.4rem",
                fontSize: "0.65rem",
                fontWeight: 700,
                letterSpacing: "0.08em",
                textTransform: "uppercase",
                color: "var(--text-muted)",
              }}
            >
              {t("schemaBrowser.heading")}
            </Text>
            {sortedDomainGroups.map(([domain, domainTables]) => {
              const domainOpen = expandedDomains.has(domain);
              return (
                <div key={domain}>
                  <Tip text={domainMap[domain]?.description || undefined}>
                    <UnstyledButton
                      onClick={() => toggleDomain(domain)}
                      aria-expanded={domainOpen}
                      data-testid={`schema-domain-${domain}`}
                      style={{
                        width: "100%",
                        textAlign: "left",
                        padding: "0.2rem 0.75rem",
                        display: "flex",
                        alignItems: "center",
                        gap: "0.25rem",
                        color: "var(--text-muted)",
                        fontSize: "0.75rem",
                        fontWeight: 600,
                      }}
                    >
                      {domainOpen ? <ChevronDown size={10} /> : <ChevronRight size={10} />}
                      <span
                        style={{
                          flex: 1,
                          overflow: "hidden",
                          textOverflow: "ellipsis",
                          whiteSpace: "nowrap",
                        }}
                      >
                        {domain}
                      </span>
                      {domainMap[domain]?.description && (
                        <Tip text={domainMap[domain]?.description}>
                          <Info
                            size={10}
                            aria-hidden
                            style={{
                              flexShrink: 0,
                              color: "var(--text-muted)",
                              opacity: 0.5,
                            }}
                          />
                        </Tip>
                      )}
                    </UnstyledButton>
                  </Tip>
                  {domainOpen &&
                    (() => {
                      const dp = domainPages[domain] ?? 0;
                      const totalDomainPages = Math.ceil(domainTables.length / DOMAIN_PAGE_SIZE);
                      const paged = domainTables.slice(
                        dp * DOMAIN_PAGE_SIZE,
                        (dp + 1) * DOMAIN_PAGE_SIZE,
                      );
                      return (
                        <>
                          {paged.map((tbl) => {
                            const tOpen = expandedTables.has(tbl.tableName);
                            return (
                              <div key={tbl.tableName}>
                                <div style={{ display: "flex", alignItems: "center" }}>
                                  <Tip
                                    text={
                                      topTab === "canvas"
                                        ? t("schemaBrowser.dragToCanvas")
                                        : t("schemaBrowser.insertQualifiedName")
                                    }
                                  >
                                    <UnstyledButton
                                      onClick={() => toggleTable(tbl.tableName)}
                                      draggable={topTab === "canvas"}
                                      onDragStart={
                                        topTab === "canvas"
                                          ? (e) => e.dataTransfer.setData("tableId", String(tbl.id))
                                          : undefined
                                      }
                                      data-testid={`schema-table-${tbl.tableName}`}
                                      aria-expanded={tOpen}
                                      style={{
                                        flex: 1,
                                        minWidth: 0,
                                        textAlign: "left",
                                        cursor: topTab === "canvas" ? "grab" : "pointer",
                                        padding: "0.18rem 0 0.18rem 1.5rem",
                                        display: "flex",
                                        alignItems: "center",
                                        gap: "0.3rem",
                                        color: "var(--text)",
                                        fontSize: "0.75rem",
                                      }}
                                      onDoubleClick={
                                        topTab === "sql" && servedSqlRef(tbl) !== null
                                          ? () => insertAtCursor(servedSqlRef(tbl) as string)
                                          : undefined
                                      }
                                    >
                                      {tOpen ? <ChevronDown size={9} /> : <ChevronRight size={9} />}
                                      <Table2
                                        size={9}
                                        aria-hidden
                                        style={{ flexShrink: 0, color: "var(--primary)" }}
                                      />
                                      <span
                                        style={{
                                          overflow: "hidden",
                                          textOverflow: "ellipsis",
                                          whiteSpace: "nowrap",
                                        }}
                                      >
                                        {tbl.alias || tbl.tableName}
                                      </span>
                                    </UnstyledButton>
                                  </Tip>
                                  <Tip text={t("schemaBrowser.insertTableReference")} named>
                                    <ActionIcon
                                      onClick={() => {
                                        const served = servedSqlRef(tbl);
                                        if (served !== null) insertAtCursor(served);
                                      }}
                                      disabled={servedSqlRef(tbl) === null}
                                      aria-label={t("schemaBrowser.insertTableReference")}
                                      variant="subtle"
                                      size="sm"
                                      data-testid={`schema-insert-table-${tbl.tableName}`}
                                      style={{
                                        flexShrink: 0,
                                        color: "var(--primary)",
                                        opacity: 0.6,
                                      }}
                                    >
                                      →
                                    </ActionIcon>
                                  </Tip>
                                  {tbl.description && (
                                    <Tip text={tbl.description}>
                                      <Info
                                        size={10}
                                        aria-hidden
                                        style={{
                                          flexShrink: 0,
                                          marginInlineEnd: "0.35rem",
                                          color: "var(--primary)",
                                          opacity: 0.7,
                                        }}
                                      />
                                    </Tip>
                                  )}
                                </div>
                                {tOpen &&
                                  [
                                    ...tbl.columns.map((col) => ({
                                      columnName: col.computedSqlAlias,
                                      dataType: col.dataType,
                                      description: col.description,
                                      virtual: false,
                                    })),
                                    {
                                      columnName: "_name_",
                                      dataType: "text",
                                      description: t("schemaBrowser.tableAliasName"),
                                      virtual: true,
                                    },
                                    {
                                      columnName: "_domain_",
                                      dataType: "text",
                                      description: t("schemaBrowser.domainId"),
                                      virtual: true,
                                    },
                                  ].map((col) => (
                                    <div
                                      key={col.columnName}
                                      style={{ display: "flex", alignItems: "center" }}
                                    >
                                      <Tip
                                        text={
                                          col.description ??
                                          (topTab === "sql"
                                            ? t("schemaBrowser.insertQuotedColumn")
                                            : undefined)
                                        }
                                      >
                                        <UnstyledButton
                                          onClick={() =>
                                            topTab === "sql"
                                              ? insertAtCursor(columnSqlRef(tbl, col.columnName))
                                              : undefined
                                          }
                                          data-testid={`schema-column-${tbl.tableName}-${col.columnName}`}
                                          style={{
                                            flex: 1,
                                            minWidth: 0,
                                            textAlign: "left",
                                            cursor: topTab === "sql" ? "pointer" : "default",
                                            padding: "0.15rem 0 0.15rem 2.5rem",
                                            display: "flex",
                                            alignItems: "center",
                                            gap: "0.3rem",
                                            color: "var(--text-muted)",
                                            fontSize: "0.72rem",
                                            fontFamily: "monospace",
                                            opacity: col.virtual ? 0.6 : 1,
                                          }}
                                        >
                                          <Columns3
                                            size={8}
                                            aria-hidden
                                            style={{
                                              flexShrink: 0,
                                              color: col.virtual ? "var(--accent)" : undefined,
                                            }}
                                          />
                                          <span
                                            style={{
                                              overflow: "hidden",
                                              textOverflow: "ellipsis",
                                              whiteSpace: "nowrap",
                                              flex: 1,
                                            }}
                                          >
                                            {col.columnName}
                                          </span>
                                          {col.dataType && (
                                            <span
                                              style={{
                                                flexShrink: 0,
                                                fontSize: "0.6rem",
                                                color: "var(--text-muted)",
                                                opacity: 0.5,
                                                fontFamily: "monospace",
                                                paddingInlineEnd: "0.1rem",
                                              }}
                                            >
                                              {col.dataType}
                                            </span>
                                          )}
                                        </UnstyledButton>
                                      </Tip>
                                      {col.description && (
                                        <Tip text={col.description}>
                                          <Info
                                            size={10}
                                            aria-hidden
                                            style={{
                                              flexShrink: 0,
                                              marginInlineEnd: "0.5rem",
                                              color: "var(--text-muted)",
                                              opacity: 0.6,
                                            }}
                                          />
                                        </Tip>
                                      )}
                                    </div>
                                  ))}
                              </div>
                            );
                          })}
                          {totalDomainPages > 1 && (
                            <div
                              style={{
                                display: "flex",
                                alignItems: "center",
                                gap: "0.25rem",
                                padding: "0.2rem 0.75rem",
                                fontSize: "0.65rem",
                                color: "var(--text-muted)",
                              }}
                            >
                              <Tip text={t("schemaBrowser.previousPage")} named>
                                <ActionIcon
                                  onClick={() =>
                                    setDomainPages((p) => ({ ...p, [domain]: dp - 1 }))
                                  }
                                  disabled={dp === 0}
                                  aria-label={t("schemaBrowser.previousPage")}
                                  variant="subtle"
                                  size="xs"
                                  data-testid={`schema-page-prev-${domain}`}
                                  style={{ color: "var(--text-muted)" }}
                                >
                                  ‹
                                </ActionIcon>
                              </Tip>
                              <Text
                                component="span"
                                style={{ fontSize: "0.65rem", color: "var(--text-muted)" }}
                              >
                                {dp * DOMAIN_PAGE_SIZE + 1}–
                                {Math.min((dp + 1) * DOMAIN_PAGE_SIZE, domainTables.length)} /{" "}
                                {domainTables.length}
                              </Text>
                              <Tip text={t("schemaBrowser.nextPage")} named>
                                <ActionIcon
                                  onClick={() =>
                                    setDomainPages((p) => ({ ...p, [domain]: dp + 1 }))
                                  }
                                  disabled={dp >= totalDomainPages - 1}
                                  aria-label={t("schemaBrowser.nextPage")}
                                  variant="subtle"
                                  size="xs"
                                  data-testid={`schema-page-next-${domain}`}
                                  style={{ color: "var(--text-muted)" }}
                                >
                                  ›
                                </ActionIcon>
                              </Tip>
                            </div>
                          )}
                        </>
                      );
                    })()}
                </div>
              );
            })}
          </div>
        </ScrollArea>
      </div>
      {sidebarOpen && (
        <SplitHandle
          orientation="vertical"
          label={t("explore.resizeSide")}
          onPointerDown={startResize}
          onKeyDown={onHandleKeyDown}
          testId="sql-schema-side-handle"
        />
      )}
    </div>
  );
}
