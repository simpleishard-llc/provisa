// Copyright (c) 2026 Kenneth Stott
// Canary: 4a0f3a53-da9d-4744-a496-386d52252d9d
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import React, { useState, useCallback, useEffect, useMemo, useRef } from "react";
import { Network, Sigma, X } from "lucide-react";
import { ActionIcon, Checkbox, Text } from "@mantine/core";
import { useTranslation } from "react-i18next";
import { autoAliasConflicts, buildSemanticMetricSql } from "./sqlHelpers";
import { CanvasTableCard } from "../../components/canvas/CanvasTableCard";
import { CARD_W, CARD_HEADER_H, COL_ROW_H, columnsTop } from "../../components/canvas/geometry";
import { approvedEdges, buildJoinSql, type ApprovedJoin } from "../../components/canvas/joinGraph";
import { fetchApprovedJoins } from "../../api/admin";
import type { CanvasTable, CanvasJoin, CanvasMetric, JoinCanvasProps } from "./types";
import type { Metric, ListedTable } from "../../types/admin";
import { dimensionLabel } from "../metrics/metricQueries";

// REQ-1322: metric card on the canvas. Distinct accent styling; checkboxes pick
// the dimensions the semantic query groups by. The UI never generates joins or
// aggregation for metrics — the server compiler is the single generator (REQ-1321) —
// and never works out a metric's dimensions: it lists the server's (REQ-1319).
function MetricCanvasCard({
  cm,
  metric,
  onMove,
  onRemove,
  selectedDims,
  onToggleDim,
}: {
  cm: CanvasMetric;
  metric: Metric;
  onMove: (x: number, y: number) => void;
  onRemove: () => void;
  selectedDims: Set<string>;
  onToggleDim: (dim: string) => void;
}) {
  const { t } = useTranslation();
  const dragRef = useRef<{ mx: number; my: number; cx: number; cy: number } | null>(null);
  const handleHeaderMouseDown = (e: React.MouseEvent) => {
    e.preventDefault();
    dragRef.current = { mx: e.clientX, my: e.clientY, cx: cm.x, cy: cm.y };
    const onMove_ = (ev: MouseEvent) => {
      if (!dragRef.current) return;
      onMove(
        dragRef.current.cx + ev.clientX - dragRef.current.mx,
        dragRef.current.cy + ev.clientY - dragRef.current.my,
      );
    };
    const onUp = () => {
      dragRef.current = null;
      document.removeEventListener("mousemove", onMove_);
      document.removeEventListener("mouseup", onUp);
    };
    document.addEventListener("mousemove", onMove_);
    document.addEventListener("mouseup", onUp);
  };
  return (
    <div
      data-testid={`canvas-metric-card-${metric.name}`}
      style={{
        position: "absolute",
        left: cm.x,
        top: cm.y,
        width: CARD_W + 40,
        background: "var(--surface)",
        border: "2px solid var(--accent)",
        borderRadius: "6px",
        boxShadow: "0 2px 8px rgba(0,0,0,0.18)",
        zIndex: 10,
        userSelect: "none",
      }}
    >
      <div
        onMouseDown={handleHeaderMouseDown}
        style={{
          height: CARD_HEADER_H,
          background: "var(--accent)",
          color: "#fff",
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          gap: "0.3rem",
          padding: "0 8px",
          borderRadius: "3px 3px 0 0",
          cursor: "grab",
        }}
      >
        <Sigma size={12} aria-hidden style={{ flexShrink: 0 }} />
        <Text
          span
          c="inherit"
          fz="0.78rem"
          fw={600}
          style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", flex: 1 }}
        >
          {metric.name}
        </Text>
        <ActionIcon
          type="button"
          variant="transparent"
          size="xs"
          c="rgba(255,255,255,0.7)"
          aria-label={t("sqlJoinCanvas.removeMetric", { metricName: metric.name })}
          data-testid="canvas-metric-card-remove"
          onMouseDown={(e) => e.stopPropagation()}
          onClick={onRemove}
        >
          <X size={11} />
        </ActionIcon>
      </div>
      <div style={{ maxHeight: 240, overflowY: "auto", padding: "0.3rem 0.5rem" }}>
        <Text component="div" fz="0.62rem" c="var(--text-muted)" mb={4}>
          {t("sqlJoinCanvas.dimensionsHeading")}
        </Text>
        {metric.dimensions.length === 0 && (
          <Text component="div" fz="0.68rem" c="var(--text-muted)" style={{ opacity: 0.6 }}>
            {t("sqlJoinCanvas.noDimensions")}
          </Text>
        )}
        {metric.dimensions.map((dim) => (
          <Checkbox
            key={dim}
            size="xs"
            label={dimensionLabel(dim)}
            checked={selectedDims.has(dim)}
            onChange={() => onToggleDim(dim)}
            data-testid={`canvas-metric-dim-${metric.name}-${dim}`}
            styles={{ label: { fontSize: "0.68rem", fontFamily: "monospace" } }}
            mb={2}
          />
        ))}
      </div>
    </div>
  );
}

export function JoinCanvas({ tables, metrics, onGenerateSql }: JoinCanvasProps) {
  const [canvasTables, setCanvasTables] = useState<CanvasTable[]>([]);
  const [canvasJoins, setCanvasJoins] = useState<CanvasJoin[]>([]);
  const [canvasMetrics, setCanvasMetrics] = useState<CanvasMetric[]>([]);
  const [selectedDims, setSelectedDims] = useState<Map<string, Set<string>>>(new Map());
  const [selectedColumns, setSelectedColumns] = useState<Map<string, Set<string>>>(new Map());
  // The tables no join reaches, named when → SQL was asked for (buildJoinSql).
  const [unjoined, setUnjoined] = useState<string[]>([]);
  const { t } = useTranslation();
  // The joins the acting role's statements may write (GET /data/sql/approved-joins).
  const [approvedJoins, setApprovedJoins] = useState<ApprovedJoin[]>([]);
  const [joinsError, setJoinsError] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    fetchApprovedJoins().then(
      (joins) => {
        if (live) setApprovedJoins(joins);
      },
      (err: unknown) => {
        if (live) setJoinsError(err instanceof Error ? err.message : String(err));
      },
    );
    return () => {
      live = false;
    };
  }, []);
  const tableNames = useMemo(() => new Map(tables.map((tbl) => [tbl.id, tbl.tableName])), [tables]);
  const [connectingMouse, setConnectingMouse] = useState<{ x: number; y: number } | null>(null);
  const connectingRef = useRef<{ tableName: string; colName: string; colIdx: number } | null>(null);
  const canvasRef = useRef<HTMLDivElement>(null);

  const tableMap = useMemo(() => {
    const m: Record<string, ListedTable> = {};
    for (const t of tables) m[t.tableName] = t;
    return m;
  }, [tables]);

  const metricMap = useMemo(() => {
    const m: Record<string, Metric> = {};
    for (const mt of metrics) m[mt.name] = mt;
    return m;
  }, [metrics]);

  const handleDrop = (e: React.DragEvent) => {
    e.preventDefault();
    // REQ-1322: metric drops render a metric card, never a table card.
    const metricName = e.dataTransfer.getData("metricName");
    if (metricName) {
      if (!metricMap[metricName]) return;
      if (canvasMetrics.some((cm) => cm.name === metricName)) return;
      const mRect = canvasRef.current?.getBoundingClientRect();
      if (!mRect) return;
      setCanvasMetrics((prev) => [
        ...prev,
        {
          name: metricName,
          x: Math.max(0, e.clientX - mRect.left - CARD_W / 2),
          y: Math.max(0, e.clientY - mRect.top - CARD_HEADER_H / 2),
        },
      ]);
      return;
    }
    const tableName = e.dataTransfer.getData("tableName");
    if (!tableName) return;
    if (canvasTables.some((ct) => ct.tableName === tableName)) return;
    const rect = canvasRef.current?.getBoundingClientRect();
    if (!rect) return;
    const x = e.clientX - rect.left - CARD_W / 2;
    const y = e.clientY - rect.top - CARD_HEADER_H / 2;
    setCanvasTables((prev) => {
      const next = [...prev, { tableName, x: Math.max(0, x), y: Math.max(0, y) }];
      // Draw the joins the server approves between the new table and the tables already on the
      // canvas: exactly the joins a statement may write (components/canvas/joinGraph.approvedEdges).
      const existingNames = new Set(prev.map((ct) => ct.tableName));
      const newJoins: CanvasJoin[] = approvedEdges(
        approvedJoins,
        tableNames,
        new Set([...existingNames, tableName]),
      ).filter((e) => e.fromTable === tableName || e.toTable === tableName);
      if (newJoins.length > 0) {
        setCanvasJoins((prevJ) => {
          // One join per canonical id: a relationship registered in both directions yields the same
          // id twice, and two joins under one React key leave a stale line when one is removed.
          const seen = new Set(prevJ.map((j) => j.id));
          const added = newJoins.filter((j) => !seen.has(j.id) && Boolean(seen.add(j.id)));
          return [...prevJ, ...added];
        });
      }
      return next;
    });
  };

  const handleDragOver = (e: React.DragEvent) => {
    e.preventDefault();
  };

  const handleMoveCard = useCallback((tableName: string, x: number, y: number) => {
    setCanvasTables((prev) =>
      prev.map((ct) => (ct.tableName === tableName ? { ...ct, x, y } : ct)),
    );
  }, []);

  const handleRemoveCard = useCallback((tableName: string) => {
    setCanvasTables((prev) => prev.filter((ct) => ct.tableName !== tableName));
    setCanvasJoins((prev) =>
      prev.filter((j) => j.fromTable !== tableName && j.toTable !== tableName),
    );
    setSelectedColumns((prev) => {
      const next = new Map(prev);
      next.delete(tableName);
      return next;
    });
  }, []);

  const handleStartConnect = useCallback(
    (tableName: string, colName: string) => {
      const ct = canvasTables.find((c) => c.tableName === tableName);
      if (!ct) return;
      const tbl = tableMap[tableName];
      if (!tbl) return;
      const colIdx = tbl.columns.findIndex((c) => c.columnName === colName);
      if (colIdx === -1) return;
      connectingRef.current = { tableName, colName, colIdx };

      const onMouseMove = (ev: MouseEvent) => {
        const rect = canvasRef.current?.getBoundingClientRect();
        if (!rect) return;
        setConnectingMouse({ x: ev.clientX - rect.left, y: ev.clientY - rect.top });
      };

      const onMouseUp = (ev: MouseEvent) => {
        document.removeEventListener("mousemove", onMouseMove);
        document.removeEventListener("mouseup", onMouseUp);

        const target = (ev.target as HTMLElement).closest("[data-col]") as HTMLElement | null;
        if (target && connectingRef.current) {
          const toTable = target.dataset.table;
          const toCol = target.dataset.col;
          const from = connectingRef.current;
          if (toTable && toCol && (toTable !== from.tableName || toCol !== from.colName)) {
            const id = `${from.tableName}-${from.colName}-to-${toTable}-${toCol}`;
            setCanvasJoins((prev) => {
              if (prev.some((j) => j.id === id)) return prev;
              return [
                ...prev,
                {
                  id,
                  fromTable: from.tableName,
                  fromCol: from.colName,
                  toTable,
                  toCol,
                  cardinality: "many-to-one",
                },
              ];
            });
          }
        }
        connectingRef.current = null;
        setConnectingMouse(null);
      };

      document.addEventListener("mousemove", onMouseMove);
      document.addEventListener("mouseup", onMouseUp);
    },
    [canvasTables, tableMap],
  );

  const handleGenerateSql = () => {
    // REQ-1322/1321: metric cards win — emit the semantic query only; the server
    // compiler expands it. Never generate joins/aggregation client-side for metrics.
    if (canvasMetrics.length > 0) {
      const cm = canvasMetrics[0];
      const dims = [...(selectedDims.get(cm.name) ?? [])];
      onGenerateSql(buildSemanticMetricSql(cm.name, dims));
      return;
    }
    if (canvasTables.length === 0) return;
    // The first table, then every table the joins reach from it, each joined on the join that
    // reached it (components/canvas/joinGraph.buildJoinSql); a table none reaches is named.
    const built = buildJoinSql(
      canvasTables.map((ct) => tableMap[ct.tableName]),
      canvasJoins,
      new Map(
        canvasTables.map((ct) => [
          ct.tableName,
          new Set(
            tableMap[ct.tableName].columns.filter((c) => c.isPrimaryKey).map((c) => c.columnName),
          ),
        ]),
      ),
      selectedColumns,
    );
    if ("unjoined" in built) {
      setUnjoined(built.unjoined);
      return;
    }
    setUnjoined([]);
    onGenerateSql(autoAliasConflicts(built.sql));
  };

  const handleClear = () => {
    setCanvasTables([]);
    setCanvasJoins([]);
    setCanvasMetrics([]);
    setSelectedDims(new Map());
    setConnectingMouse(null);
    connectingRef.current = null;
  };

  const fromPort = (ct: CanvasTable, colIdx: number) => ({
    x: ct.x + CARD_W,
    y: ct.y + columnsTop(true) + colIdx * COL_ROW_H + COL_ROW_H / 2,
  });
  const toPort = (ct: CanvasTable, colIdx: number) => ({
    x: ct.x,
    y: ct.y + columnsTop(true) + colIdx * COL_ROW_H + COL_ROW_H / 2,
  });

  const bezierPath = (from: { x: number; y: number }, to: { x: number; y: number }) => {
    const dx = Math.max(40, Math.abs(to.x - from.x) * 0.5);
    return `M ${from.x},${from.y} C ${from.x + dx},${from.y} ${to.x - dx},${to.y} ${to.x},${to.y}`;
  };

  const bezierMid = (from: { x: number; y: number }, to: { x: number; y: number }) => {
    const dx = Math.max(40, Math.abs(to.x - from.x) * 0.5);
    const cp1x = from.x + dx,
      cp1y = from.y;
    const cp2x = to.x - dx,
      cp2y = to.y;
    const t = 0.5;
    const x =
      Math.pow(1 - t, 3) * from.x +
      3 * Math.pow(1 - t, 2) * t * cp1x +
      3 * (1 - t) * Math.pow(t, 2) * cp2x +
      Math.pow(t, 3) * to.x;
    const y =
      Math.pow(1 - t, 3) * from.y +
      3 * Math.pow(1 - t, 2) * t * cp1y +
      3 * (1 - t) * Math.pow(t, 2) * cp2y +
      Math.pow(t, 3) * to.y;
    return { x, y };
  };

  return (
    <div style={{ flex: 1, display: "flex", flexDirection: "column", overflow: "hidden" }}>
      <div
        style={{
          display: "flex",
          alignItems: "center",
          gap: "0.5rem",
          padding: "0.4rem 0.75rem",
          borderBottom: "1px solid var(--border)",
          flexShrink: 0,
          background: "var(--surface)",
        }}
      >
        <button
          className="btn-primary"
          style={{ fontSize: "0.78rem", padding: "0.25rem 0.6rem" }}
          onClick={handleGenerateSql}
          disabled={canvasTables.length === 0 && canvasMetrics.length === 0}
        >
          → SQL
        </button>
        <button
          className="btn-secondary"
          style={{ fontSize: "0.78rem", padding: "0.25rem 0.6rem" }}
          onClick={handleClear}
          disabled={canvasTables.length === 0 && canvasMetrics.length === 0}
        >
          Clear
        </button>
        <span
          style={{ fontSize: "0.72rem", color: "var(--text-muted)", marginInlineStart: "0.5rem" }}
        >
          {canvasTables.length > 0
            ? `${canvasTables.length} table${canvasTables.length !== 1 ? "s" : ""}, ${canvasJoins.length} join${canvasJoins.length !== 1 ? "s" : ""}`
            : ""}
        </span>
        {joinsError && (
          <span
            role="alert"
            data-testid="join-canvas-joins-error"
            style={{ fontSize: "0.72rem", color: "var(--danger, #c0392b)" }}
          >
            {t("sqlCanvasTableCard.joinsUnavailable", { reason: joinsError })}
          </span>
        )}
        {unjoined.length > 0 && (
          <span
            role="alert"
            data-testid="join-canvas-unjoined"
            style={{ fontSize: "0.72rem", color: "var(--danger, #c0392b)" }}
          >
            {t("sqlCanvasTableCard.unjoined", { tables: unjoined.join(", ") })}
          </span>
        )}
      </div>

      <div
        ref={canvasRef}
        onDrop={handleDrop}
        onDragOver={handleDragOver}
        data-testid="join-canvas"
        style={{
          flex: 1,
          position: "relative",
          overflow: "hidden",
          background: "var(--bg)",
        }}
      >
        <div
          style={{
            position: "absolute",
            inset: 0,
            backgroundImage: "radial-gradient(circle, rgba(100,100,100,0.25) 1px, transparent 1px)",
            backgroundSize: "22px 22px",
            pointerEvents: "none",
          }}
        />

        {canvasTables.length === 0 && canvasMetrics.length === 0 && (
          <div
            style={{
              position: "absolute",
              inset: 0,
              display: "flex",
              flexDirection: "column",
              alignItems: "center",
              justifyContent: "center",
              gap: "0.75rem",
              color: "var(--text-muted)",
              pointerEvents: "none",
            }}
          >
            <Network size={40} style={{ opacity: 0.3 }} />
            <span style={{ fontSize: "0.85rem", opacity: 0.6 }}>
              Drag tables from the sidebar onto this canvas
            </span>
          </div>
        )}

        <svg
          style={{
            position: "absolute",
            inset: 0,
            width: "100%",
            height: "100%",
            pointerEvents: "none",
            overflow: "visible",
            zIndex: 5,
          }}
        >
          {canvasJoins.map((join) => {
            const fromCt = canvasTables.find((c) => c.tableName === join.fromTable);
            const toCt = canvasTables.find((c) => c.tableName === join.toTable);
            if (!fromCt || !toCt) return null;
            const fromTbl = tableMap[join.fromTable];
            const toTbl = tableMap[join.toTable];
            if (!fromTbl || !toTbl) return null;
            const fromColIdx = fromTbl.columns.findIndex((c) => c.columnName === join.fromCol);
            const toColIdx = toTbl.columns.findIndex((c) => c.columnName === join.toCol);
            if (fromColIdx === -1 || toColIdx === -1) return null;
            const fp = fromPort(fromCt, fromColIdx);
            const tp = toPort(toCt, toColIdx);
            return (
              <path
                key={join.id}
                data-testid={`canvas-join-line-${join.id}`}
                d={bezierPath(fp, tp)}
                fill="none"
                stroke="var(--primary)"
                strokeWidth={2}
                opacity={0.7}
              />
            );
          })}

          {/* eslint-disable react-hooks/refs --
              transient connecting-line overlay reads connectingRef.current during
              render; the read is paired with connectingMouse state, which is updated
              on every mousemove and drives this re-render, so the ref value is current */}
          {connectingMouse &&
            connectingRef.current &&
            (() => {
              const fromCt = canvasTables.find(
                (c) => c.tableName === connectingRef.current!.tableName,
              );
              if (!fromCt) return null;
              const fp = fromPort(fromCt, connectingRef.current.colIdx);
              const tp = connectingMouse;
              const dx = Math.max(40, Math.abs(tp.x - fp.x) * 0.5);
              return (
                <path
                  d={`M ${fp.x},${fp.y} C ${fp.x + dx},${fp.y} ${tp.x - dx},${tp.y} ${tp.x},${tp.y}`}
                  fill="none"
                  stroke="var(--primary)"
                  strokeWidth={1.5}
                  strokeDasharray="5,4"
                  opacity={0.6}
                />
              );
            })()}
          {/* eslint-enable react-hooks/refs */}
        </svg>

        {canvasJoins.map((join) => {
          const fromCt = canvasTables.find((c) => c.tableName === join.fromTable);
          const toCt = canvasTables.find((c) => c.tableName === join.toTable);
          if (!fromCt || !toCt) return null;
          const fromTbl = tableMap[join.fromTable];
          const toTbl = tableMap[join.toTable];
          if (!fromTbl || !toTbl) return null;
          const fromColIdx = fromTbl.columns.findIndex((c) => c.columnName === join.fromCol);
          const toColIdx = toTbl.columns.findIndex((c) => c.columnName === join.toCol);
          if (fromColIdx === -1 || toColIdx === -1) return null;
          const fp = fromPort(fromCt, fromColIdx);
          const tp = toPort(toCt, toColIdx);
          const mid = bezierMid(fp, tp);
          return (
            <div
              key={`label-${join.id}`}
              style={{
                position: "absolute",
                left: mid.x,
                top: mid.y,
                transform: "translate(-50%, -50%)",
                zIndex: 20,
                display: "flex",
                alignItems: "center",
                gap: "0.25rem",
                background: "var(--surface)",
                border: "1px solid var(--border)",
                borderRadius: "12px",
                padding: "2px 6px",
                fontSize: "0.68rem",
                boxShadow: "0 1px 4px rgba(0,0,0,0.15)",
              }}
            >
              <select
                value={join.cardinality}
                onChange={(e) =>
                  setCanvasJoins((prev) =>
                    prev.map((j) =>
                      j.id === join.id
                        ? { ...j, cardinality: e.target.value as "many-to-one" | "one-to-many" }
                        : j,
                    ),
                  )
                }
                style={{
                  fontSize: "0.68rem",
                  background: "none",
                  border: "none",
                  color: "var(--text)",
                  cursor: "pointer",
                  padding: 0,
                }}
              >
                <option value="many-to-one">N:1</option>
                <option value="one-to-many">1:N</option>
              </select>
              <button
                data-testid={`canvas-join-remove-${join.id}`}
                onClick={() => setCanvasJoins((prev) => prev.filter((j) => j.id !== join.id))}
                style={{
                  background: "none",
                  border: "none",
                  color: "var(--text-muted)",
                  cursor: "pointer",
                  padding: 0,
                  lineHeight: 1,
                  fontSize: "0.7rem",
                }}
              >
                ✕
              </button>
            </div>
          );
        })}

        {canvasMetrics.map((cm) => {
          const metric = metricMap[cm.name];
          if (!metric) return null;
          return (
            <MetricCanvasCard
              key={cm.name}
              cm={cm}
              metric={metric}
              onMove={(x, y) =>
                setCanvasMetrics((prev) =>
                  prev.map((c) => (c.name === cm.name ? { ...c, x, y } : c)),
                )
              }
              onRemove={() => {
                setCanvasMetrics((prev) => prev.filter((c) => c.name !== cm.name));
                setSelectedDims((prev) => {
                  const next = new Map(prev);
                  next.delete(cm.name);
                  return next;
                });
              }}
              selectedDims={selectedDims.get(cm.name) ?? new Set()}
              onToggleDim={(dim) =>
                setSelectedDims((prev) => {
                  const next = new Map(prev);
                  const dims = new Set(next.get(cm.name) ?? []);
                  if (dims.has(dim)) dims.delete(dim);
                  else dims.add(dim);
                  next.set(cm.name, dims);
                  return next;
                })
              }
            />
          );
        })}

        {canvasTables.map((ct) => {
          const tbl = tableMap[ct.tableName];
          if (!tbl) return null;
          return (
            <CanvasTableCard
              key={ct.tableName}
              ct={ct}
              tbl={tbl}
              onMove={(x, y) => handleMoveCard(ct.tableName, x, y)}
              onRemove={() => handleRemoveCard(ct.tableName)}
              onStartConnect={(colName) => handleStartConnect(ct.tableName, colName)}
              selection={{
                selected: selectedColumns.get(ct.tableName) ?? new Set(),
                onToggle: (colName) =>
                  setSelectedColumns((prev) => {
                    const next = new Map(prev);
                    const cols = new Set(next.get(ct.tableName) ?? []);
                    if (cols.has(colName)) cols.delete(colName);
                    else cols.add(colName);
                    next.set(ct.tableName, cols);
                    return next;
                  }),
                onSetAll: (cols) =>
                  setSelectedColumns((prev) => new Map(prev).set(ct.tableName, new Set(cols))),
              }}
            />
          );
        })}
      </div>
    </div>
  );
}
