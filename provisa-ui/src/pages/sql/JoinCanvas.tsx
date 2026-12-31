// Copyright (c) 2026 Kenneth Stott
// Canary: 4a0f3a53-da9d-4744-a496-386d52252d9d
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import React, { useState, useCallback, useEffect, useLayoutEffect, useMemo, useRef } from "react";
import { Network, Sigma, X } from "lucide-react";
import { ActionIcon, Button, Checkbox, Text } from "@mantine/core";
import { useTranslation } from "react-i18next";
import { buildSemanticMetricSql } from "./sqlHelpers";
import { JoinLabel } from "./JoinLabel";
import { ConnectPanel, type ConnectAsk } from "./ConnectPanel";
import {
  drawnAliases,
  freeSpot,
  isOnCanvas,
  placeRoute,
  type Box,
  type Point,
} from "./tableRoutes";
import { Tip } from "../../components/Tip";
import { CanvasTableCard } from "../../components/canvas/CanvasTableCard";
import { CARD_W, CARD_HEADER_H, COL_ROW_H, columnsTop } from "../../components/canvas/geometry";
import {
  editSqlCanvas,
  fetchSqlCanvas,
  type SqlCanvasEdit,
  type SqlCanvasModel,
  type TableRoute,
} from "../../api/admin";
import type { CanvasMetric, JoinCanvasProps } from "./types";
import type { Metric } from "../../types/admin";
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
          data-changes="false"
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
            data-changes="false"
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

// REQ-2429: the Canvas always shows the SQL. The statement is the one source: the server reads it
// into what the Canvas draws (POST /data/sql/canvas), and each Canvas edit is an edit of the
// statement the server writes back (POST /data/sql/canvas/edit), its other clauses as written.
// The Canvas keeps only where each card sits, by alias. The UI never parses SQL.
const READ_DELAY_MS = 250;
// Room between auto-placed cards for a join line and its label.
const GAP = 200;
const ROW_GAP = 40;
const MARGIN = 24;

/**
 * Where each card the reader has not placed sits: rows across the canvas's width, as many cards
 * to a row as fit, each row below the tallest card of the one above (``heights``, in order).
 */
function autoPlace(heights: number[], width: number): { x: number; y: number }[] {
  const perRow = Math.max(1, Math.floor((width - MARGIN + GAP) / (CARD_W + GAP)));
  const out: { x: number; y: number }[] = [];
  let top = MARGIN;
  for (let row = 0; row * perRow < heights.length; row++) {
    const inRow = heights.slice(row * perRow, (row + 1) * perRow);
    inRow.forEach((_, k) => out.push({ x: MARGIN + k * (CARD_W + GAP), y: top }));
    top += Math.max(...inRow) + ROW_GAP;
  }
  return out;
}

type DrawnTable = SqlCanvasModel["tables"][number];
/** Where an edit's new cards sit, told once the server has named them. */
type PlaceAdded = (added: DrawnTable[]) => [alias: string, at: Point][];

const cardHeight = (rows: number) => columnsTop(true) + rows * COL_ROW_H;

export function JoinCanvas({
  tables,
  metrics,
  sql,
  onSqlChange,
  domains,
  active,
}: JoinCanvasProps) {
  const { t } = useTranslation();
  // What the server last drew of a statement that parses; kept while the SQL has an error.
  const [model, setModel] = useState<SqlCanvasModel | null>(null);
  const [parseError, setParseError] = useState<SqlCanvasModel["error"]>(null);
  const [readError, setReadError] = useState<string | null>(null);
  const [editError, setEditError] = useState<string | null>(null);
  const [positions, setPositions] = useState<Map<string, { x: number; y: number }>>(new Map());
  // The statement the latest read or edit was for: an answer for any other is stale.
  const latest = useRef(sql);
  useEffect(() => {
    latest.current = sql;
  }, [sql]);

  const heldAliases = useRef<Set<string>>(new Set());
  const accept = useCallback((drawn: SqlCanvasModel, place?: PlaceAdded) => {
    if (drawn.error !== null) {
      setParseError(drawn.error);
      return;
    }
    setParseError(null);
    if (place !== undefined) {
      // A new table sits where it was put: the aliases the server gave them are the new ones.
      const added = place(drawn.tables.filter((tb) => !heldAliases.current.has(tb.alias)));
      setPositions((p) => new Map([...p, ...added]));
    }
    heldAliases.current = new Set(drawn.tables.map((tb) => tb.alias));
    setModel(drawn);
  }, []);

  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    const handle = window.setTimeout(() => {
      fetchSqlCanvas(sql, controller.signal).then(
        (drawn) => {
          if (latest.current !== sql) return;
          setReadError(null);
          accept(drawn);
        },
        (err: unknown) => {
          if (controller.signal.aborted || latest.current !== sql) return;
          setReadError(err instanceof Error ? err.message : String(err));
        },
      );
    }, READ_DELAY_MS);
    return () => {
      window.clearTimeout(handle);
      controller.abort();
    };
  }, [sql, active, accept]);

  const tableById = useMemo(() => new Map(tables.map((tb) => [tb.id, tb])), [tables]);
  const metricMap = useMemo(() => new Map(metrics.map((mt) => [mt.name, mt])), [metrics]);
  const canvasRef = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  useLayoutEffect(() => {
    const measure = () => setWidth(canvasRef.current?.clientWidth ?? 0);
    measure();
    window.addEventListener("resize", measure);
    return () => window.removeEventListener("resize", measure);
  }, [active]);
  const drawnTables = useMemo(() => {
    if (model === null) return [];
    const held = model.tables.flatMap((tb) => {
      const tbl = tableById.get(tb.tableId);
      const expressions = model.expressions.filter((e) => e.alias === tb.alias);
      return tbl ? [{ ...tb, tbl, expressions }] : [];
    });
    const placed = autoPlace(
      held.map((d) => cardHeight(d.tbl.columns.length + d.expressions.length)),
      width,
    );
    return held.map((d, i) => {
      // A card the reader moved or dropped sits there; any other is laid out in rows.
      const at = positions.get(d.alias);
      return { ...d, ...(at === undefined ? placed[i] : at) };
    });
  }, [model, tableById, positions, width]);
  // The content the canvas scrolls over: every card, and a margin past the farthest.
  const extent = useMemo(() => {
    const boxes = drawnTables.map((d) => ({
      right: d.x + CARD_W,
      bottom: d.y + cardHeight(d.tbl.columns.length + d.expressions.length),
    }));
    return {
      width: Math.max(0, ...boxes.map((b) => b.right)) + MARGIN,
      height: Math.max(0, ...boxes.map((b) => b.bottom)) + MARGIN,
    };
  }, [drawnTables]);
  const byAlias = useMemo(() => new Map(drawnTables.map((d) => [d.alias, d])), [drawnTables]);
  const blocked = parseError !== null || (model !== null && !model.editable);

  // Edits run one after another, each on the statement as the one before left it: two quick
  // ticks are two edits, never the second lost.
  const queue = useRef<Promise<void>>(Promise.resolve());
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  const edit = useCallback(
    (change: SqlCanvasEdit, place?: PlaceAdded) => {
      if (parseError !== null) return queue.current;
      queue.current = queue.current.then(async () => {
        const from = latest.current;
        try {
          const done = await editSqlCanvas(from, change);
          if (!mounted.current || latest.current !== from) return;
          setEditError(null);
          latest.current = done.sql;
          onSqlChange(done.sql);
          accept(done.canvas, place);
        } catch (err: unknown) {
          if (mounted.current) setEditError(err instanceof Error ? err.message : String(err));
        }
      });
      return queue.current;
    },
    [parseError, onSqlChange, accept],
  );

  // REQ-2506, "Keep only matches": every join of the statement INNER. Read from the statement; the
  // reader's choice stands for a statement with no join yet, and is off (LEFT) until made.
  const joinTypes = model === null ? [] : model.joinTypes;
  const [chosenType, setChosenType] = useState<"left" | "inner">("left");
  const onlyMatches =
    joinTypes.length === 0 ? chosenType === "inner" : joinTypes.every((j) => j === "inner");
  const joinType = onlyMatches ? "inner" : "left";
  const keepOnlyMatches = (on: boolean) => {
    const type = on ? "inner" : "left";
    setChosenType(type);
    if (joinTypes.length > 0) void edit({ op: "setJoinTypes", type });
  };

  // REQ-2506, "How do these connect?": the cards the reader selected, what is asked, and the route
  // pointed at.
  const [selection, setSelection] = useState<ReadonlySet<string>>(new Set());
  const picked = drawnTables.filter((d) => selection.has(d.alias));
  const [ask, setAsk] = useState<ConnectAsk | null>(null);
  const [preview, setPreview] = useState<TableRoute | null>(null);
  const closePanel = () => {
    setAsk(null);
    setPreview(null);
  };
  // What is asked about stays asked only while its cards are drawn.
  const asked = ask !== null && ask.aliases.every((a) => byAlias.has(a)) ? ask : null;
  const togglePick = (alias: string) =>
    setSelection((held) => {
      const next = new Set(held);
      if (!next.delete(alias)) next.add(alias);
      return next;
    });
  const askAbout = (question: ConnectAsk) => {
    setPreview(null);
    setAsk(question);
  };
  const askPicked = () =>
    askAbout({
      aliases: picked.map((d) => d.alias),
      tableIds: picked.map((d) => d.tbl.id),
      joined: [],
      loose: null,
    });
  /** The card with what it is joined to, and the rest of the Canvas, each as one table. */
  const askLoose = (alias: string) => {
    const group = drawnTables.find((d) => d.alias === alias)?.group;
    const cards = [
      ...drawnTables.filter((d) => d.alias === alias),
      ...drawnTables.filter((d) => d.alias !== alias),
    ];
    const own = cards.flatMap((d, i) => (d.group === group ? [i] : []));
    askAbout({
      aliases: cards.map((d) => d.alias),
      tableIds: cards.map((d) => d.tbl.id),
      joined: [own, cards.flatMap((_, i) => (own.includes(i) ? [] : [i]))],
      loose: alias,
    });
  };
  const routeAliases = (route: TableRoute) =>
    drawnAliases(route, asked === null ? [] : asked.aliases, model === null ? [] : model.tables);
  /** Each table of a route with its columns and where its card is, or would be. */
  const laidOut = (route: TableRoute) => {
    const boxes: Box[] = drawnTables.map((d) => ({
      x: d.x,
      y: d.y,
      w: CARD_W,
      h: cardHeight(d.tbl.columns.length + d.expressions.length),
    }));
    const aliases = routeAliases(route);
    const columns = route.tables.map((tb) => tableById.get(tb.tableId)?.columns ?? []);
    const placed = placeRoute(
      route,
      aliases.map((a) => (a === null ? null : boxes[drawnTables.findIndex((d) => d.alias === a)])),
      columns.map((c) => cardHeight(c.length)),
      CARD_W,
      boxes,
      MARGIN,
    );
    return placed.map((box, i) => ({ ...box, alias: aliases[i], columns: columns[i] }));
  };
  const addRoute = (route: TableRoute) => {
    const cards = laidOut(route);
    // The cards drawn now stay where they are; each new one takes the place it was previewed in.
    const now = drawnTables.map((d): [string, Point] => [d.alias, { x: d.x, y: d.y }]);
    void edit(
      {
        op: "addRoute",
        tables: route.tables.map((tb, i) => ({ tableId: tb.tableId, alias: cards[i].alias })),
        steps: route.steps.map(({ from, to, fromColumns, toColumns }) => ({
          from,
          to,
          fromColumns,
          toColumns,
        })),
        type: joinType,
      },
      (added) => {
        closePanel();
        setSelection(new Set());
        const places = route.tables.flatMap((tb, i) =>
          cards[i].alias === null ? [{ tableId: tb.tableId, x: cards[i].x, y: cards[i].y }] : [],
        );
        return [
          ...now,
          ...added.flatMap((tb): [string, Point][] => {
            const at = places.find((p) => p.tableId === tb.tableId);
            return at === undefined ? [] : [[tb.alias, { x: at.x, y: at.y }]];
          }),
        ];
      },
    );
  };
  const previewed = asked === null || preview === null ? null : laidOut(preview);
  const tableLabel = (tableId: number, name: string) => {
    const tbl = tableById.get(tableId);
    return tbl === undefined ? name : tbl.alias || tbl.tableName;
  };
  /** A card by its table's name, with its alias where another card has that name too. */
  const cardName = (alias: string) => {
    const called = (d: (typeof drawnTables)[number]) => d.tbl.alias || d.tbl.tableName;
    const card = byAlias.get(alias);
    if (card === undefined) return alias;
    const same = drawnTables.filter((d) => called(d) === called(card)).length > 1;
    return same ? `${called(card)} (${alias})` : called(card);
  };

  const [connectingMouse, setConnectingMouse] = useState<{ x: number; y: number } | null>(null);
  const connectingRef = useRef<{ alias: string; colName: string; colIdx: number } | null>(null);

  /** A point on the screen as a point on the canvas's content, scrolled as it is. */
  const canvasPoint = (clientX: number, clientY: number): { x: number; y: number } | null => {
    const el = canvasRef.current;
    if (!el) return null;
    const rect = el.getBoundingClientRect();
    return { x: clientX - rect.left + el.scrollLeft, y: clientY - rect.top + el.scrollTop };
  };

  const handleDrop = (e: React.DragEvent) => {
    e.preventDefault();
    const at = canvasPoint(e.clientX, e.clientY);
    if (at === null) return;
    at.x = Math.max(0, at.x - CARD_W / 2);
    at.y = Math.max(0, at.y - CARD_HEADER_H / 2);
    // REQ-1322: a metric starts its own semantic query; the server compiler expands it.
    const metricName = e.dataTransfer.getData("metricName");
    if (metricName) {
      if (!metricMap.has(metricName)) return;
      if (sql.trim() !== "") {
        // A metric's semantic query is a statement of its own: it never replaces one written.
        setEditError(t("sqlJoinCanvas.metricNeedsEmpty"));
        return;
      }
      setEditError(null);
      onSqlChange(buildSemanticMetricSql(metricName, []));
      return;
    }
    // By id: two domains may each hold a table of one name.
    const tableId = Number(e.dataTransfer.getData("tableId"));
    if (!tableById.has(tableId)) return;
    void edit({ op: "addTable", tableId, type: joinType }, (added) => {
      // The server may add the junction table that relates it to a drawn one, before it.
      const dropped = added.findLast((tb) => tb.tableId === tableId);
      const boxes: Box[] = drawnTables.map((d) => ({
        x: d.x,
        y: d.y,
        w: CARD_W,
        h: cardHeight(d.tbl.columns.length + d.expressions.length),
      }));
      const size = (id: number) => ({
        w: CARD_W,
        h: cardHeight(tableById.get(id)?.columns.length ?? 0),
      });
      const taken = [...boxes, { ...at, ...size(tableId) }];
      const between = {
        x: (at.x + Math.max(...boxes.map((b) => b.x))) / 2,
        y: (at.y + Math.max(...boxes.map((b) => b.y))) / 2,
      };
      return added.map((tb): [string, Point] => {
        if (tb === dropped) return [tb.alias, at];
        const spot = freeSpot(between, size(tb.tableId), taken, MARGIN);
        taken.push({ ...spot, ...size(tb.tableId) });
        return [tb.alias, spot];
      });
    });
  };

  const handleStartConnect = useCallback(
    (alias: string, colName: string) => {
      const d = byAlias.get(alias);
      if (!d) return;
      const colIdx = d.tbl.columns.findIndex((c) => c.columnName === colName);
      if (colIdx === -1) return;
      connectingRef.current = { alias, colName, colIdx };
      const onMouseMove = (ev: MouseEvent) => {
        const at = canvasPoint(ev.clientX, ev.clientY);
        if (at !== null) setConnectingMouse(at);
      };
      const onMouseUp = (ev: MouseEvent) => {
        document.removeEventListener("mousemove", onMouseMove);
        document.removeEventListener("mouseup", onMouseUp);
        const target = (ev.target as HTMLElement).closest("[data-col]") as HTMLElement | null;
        const from = connectingRef.current;
        if (target && from) {
          const toAlias = target.dataset.table;
          const toCol = target.dataset.col;
          if (toAlias && toCol && toAlias !== from.alias) {
            void edit({
              op: "addJoin",
              fromAlias: from.alias,
              fromColumn: from.colName,
              toAlias,
              toColumn: toCol,
              type: joinType,
            });
          }
        }
        connectingRef.current = null;
        setConnectingMouse(null);
      };
      document.addEventListener("mousemove", onMouseMove);
      document.addEventListener("mouseup", onMouseUp);
    },
    [byAlias, edit, joinType],
  );

  const toggleColumns = (alias: string, cols: string[]) => {
    for (const column of cols) void edit({ op: "toggleColumn", alias, column });
  };

  const fromPort = (d: { x: number; y: number }, colIdx: number) => ({
    x: d.x + CARD_W,
    y: d.y + columnsTop(true) + colIdx * COL_ROW_H + COL_ROW_H / 2,
  });
  const toPort = (d: { x: number; y: number }, colIdx: number) => ({
    x: d.x,
    y: d.y + columnsTop(true) + colIdx * COL_ROW_H + COL_ROW_H / 2,
  });
  const bezierPath = (from: { x: number; y: number }, to: { x: number; y: number }) => {
    const dx = Math.max(40, Math.abs(to.x - from.x) * 0.5);
    return `M ${from.x},${from.y} C ${from.x + dx},${from.y} ${to.x - dx},${to.y} ${to.x},${to.y}`;
  };
  const bezierMid = (from: { x: number; y: number }, to: { x: number; y: number }) => {
    const dx = Math.max(40, Math.abs(to.x - from.x) * 0.5);
    const c1 = { x: from.x + dx, y: from.y };
    const c2 = { x: to.x - dx, y: to.y };
    const p = 0.5;
    const q = 1 - p;
    return {
      x: q ** 3 * from.x + 3 * q ** 2 * p * c1.x + 3 * q * p ** 2 * c2.x + p ** 3 * to.x,
      y: q ** 3 * from.y + 3 * q ** 2 * p * c1.y + 3 * q * p ** 2 * c2.y + p ** 3 * to.y,
    };
  };

  // Each join line between two drawn cards: its id, ends and whether a relationship approves it.
  const lines = (model?.joins ?? []).flatMap((j) => {
    const a = byAlias.get(j.fromAlias);
    const b = byAlias.get(j.toAlias);
    if (!a || !b) return [];
    const ai = a.tbl.columns.findIndex(
      (c) => c.columnName.toLowerCase() === j.fromColumn.toLowerCase(),
    );
    const bi = b.tbl.columns.findIndex(
      (c) => c.columnName.toLowerCase() === j.toColumn.toLowerCase(),
    );
    if (ai === -1 || bi === -1) return [];
    const id = `${j.fromAlias}__${j.fromColumn}__${j.toAlias}__${j.toColumn}`;
    // A line leaves the card on the left from its right edge and enters the other's left edge.
    const [left, li, right, ri] = a.x <= b.x ? [a, ai, b, bi] : [b, bi, a, ai];
    return [{ id, join: j, fp: fromPort(left, li), tp: toPort(right, ri) }];
  });

  const metric = model?.metric ?? null;
  const metricDef = metric === null ? undefined : metricMap.get(metric.name);
  const notes: { testId: string; text: string }[] = [];
  if (parseError !== null) {
    notes.push({
      testId: "join-canvas-sql-error",
      text:
        parseError.line === null
          ? t("sqlJoinCanvas.sqlErrorNoPosition", { message: parseError.message })
          : t("sqlJoinCanvas.sqlError", {
              line: parseError.line,
              col: parseError.col,
              message: parseError.message,
            }),
    });
  }
  if (readError !== null)
    notes.push({
      testId: "join-canvas-read-error",
      text: t("sqlJoinCanvas.readFailed", { reason: readError }),
    });
  if (editError !== null)
    notes.push({
      testId: "join-canvas-edit-error",
      text: t("sqlJoinCanvas.editRefused", { reason: editError }),
    });
  if (model !== null && !model.editable && model.metric === null)
    notes.push({ testId: "join-canvas-read-only", text: t("sqlJoinCanvas.readOnly") });

  return (
    <div style={{ flex: 1, display: "flex", flexDirection: "column", overflow: "hidden" }}>
      <div
        style={{
          display: "flex",
          alignItems: "center",
          flexWrap: "wrap",
          gap: "0.5rem",
          padding: "0.4rem 0.75rem",
          borderBottom: "1px solid var(--border)",
          flexShrink: 0,
          background: "var(--surface)",
          // The height the ask button takes: the Canvas does not move as it comes and goes.
          minHeight: 36,
        }}
      >
        <Text span fz="0.72rem" c="var(--text-muted)" data-testid="join-canvas-count">
          {drawnTables.length > 0
            ? t("sqlJoinCanvas.count", { tables: drawnTables.length, joins: lines.length })
            : ""}
        </Text>
        {metric === null && (
          <Tip text={t("sqlJoinCanvas.onlyMatchesHelp")}>
            <Checkbox
              data-changes="false"
              size="xs"
              label={t("sqlJoinCanvas.onlyMatches")}
              checked={onlyMatches}
              indeterminate={!onlyMatches && joinTypes.includes("inner")}
              disabled={blocked}
              onChange={(e) => keepOnlyMatches(e.currentTarget.checked)}
              data-testid="join-canvas-only-matches"
            />
          </Tip>
        )}
        {picked.length >= 2 ? (
          <Button
            size="compact-xs"
            variant="light"
            disabled={blocked}
            onClick={askPicked}
            data-testid="join-canvas-ask-connect"
          >
            {t("sqlJoinCanvas.connect.ask")}
          </Button>
        ) : (
          drawnTables.length >= 2 && (
            <Text span fz="0.72rem" c="var(--text-muted)" data-testid="join-canvas-pick-hint">
              {t("sqlJoinCanvas.connect.pickHint")}
            </Text>
          )
        )}
        {notes.map((n) => (
          <Text
            key={n.testId}
            span
            role="alert"
            data-testid={n.testId}
            fz="0.72rem"
            c="var(--danger, #c0392b)"
          >
            {n.text}
          </Text>
        ))}
      </div>

      <div style={{ flex: 1, display: "flex", minHeight: 0 }}>
        <div style={{ flex: 1, position: "relative", overflow: "hidden", background: "var(--bg)" }}>
          <div
            ref={canvasRef}
            onDrop={handleDrop}
            onDragOver={(e) => e.preventDefault()}
            data-testid="join-canvas"
            style={{ position: "absolute", inset: 0, overflow: "auto" }}
          >
            <div
              data-testid="join-canvas-content"
              onClick={(e) => {
                // A click on the canvas itself, not on a card, lets the selected cards go.
                if (e.target === e.currentTarget) setSelection(new Set());
              }}
              style={{
                position: "relative",
                width: extent.width,
                height: extent.height,
                minWidth: "100%",
                minHeight: "100%",
              }}
            >
              <div
                style={{
                  position: "absolute",
                  inset: 0,
                  backgroundImage:
                    "radial-gradient(circle, rgba(100,100,100,0.25) 1px, transparent 1px)",
                  backgroundSize: "22px 22px",
                  pointerEvents: "none",
                }}
              />

              {drawnTables.length === 0 && metric === null && (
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
                    {t("sqlJoinCanvas.dropHint")}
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
                {lines.map(({ id, join, fp, tp }) => (
                  <path
                    key={id}
                    data-testid={`canvas-join-line-${id}`}
                    data-approved={join.approved ? "true" : "false"}
                    d={bezierPath(fp, tp)}
                    fill="none"
                    stroke={join.approved ? "var(--primary)" : "var(--warning, #d08000)"}
                    strokeWidth={2}
                    strokeDasharray={join.approved ? undefined : "6,4"}
                    opacity={0.8}
                  />
                ))}
                {previewed !== null &&
                  preview !== null &&
                  preview.steps.flatMap((s, i) =>
                    s.fromColumns.map((column, k) => {
                      const port = (at: number, name: string, side: typeof fromPort) =>
                        side(
                          previewed[at],
                          previewed[at].columns.findIndex((c) => c.columnName === name),
                        );
                      const [left, lc, right, rc] =
                        previewed[s.from].x <= previewed[s.to].x
                          ? [s.from, column, s.to, s.toColumns[k]]
                          : [s.to, s.toColumns[k], s.from, column];
                      return (
                        <path
                          key={`preview-${i}-${k}`}
                          data-testid="canvas-preview-line"
                          d={bezierPath(port(left, lc, fromPort), port(right, rc, toPort))}
                          fill="none"
                          stroke="var(--primary)"
                          strokeWidth={3}
                          strokeDasharray="2,5"
                          strokeLinecap="round"
                        />
                      );
                    }),
                  )}
                {/* eslint-disable react-hooks/refs --
              transient connecting-line overlay reads connectingRef.current during
              render; the read is paired with connectingMouse state, which is updated
              on every mousemove and drives this re-render, so the ref value is current */}
                {connectingMouse &&
                  connectingRef.current &&
                  (() => {
                    const d = byAlias.get(connectingRef.current!.alias);
                    if (!d) return null;
                    const fp = fromPort(d, connectingRef.current.colIdx);
                    return (
                      <path
                        d={bezierPath(fp, connectingMouse)}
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

              {lines.map(({ id, join, fp, tp }) => (
                <JoinLabel
                  key={`label-${id}`}
                  id={id}
                  join={join}
                  at={bezierMid(fp, tp)}
                  disabled={blocked}
                  onChoose={(type) => void edit({ op: "setJoinType", alias: join.joined, type })}
                  onRemove={() =>
                    void edit({
                      op: "removeJoin",
                      fromAlias: join.fromAlias,
                      fromColumn: join.fromColumn,
                      toAlias: join.toAlias,
                      toColumn: join.toColumn,
                    })
                  }
                />
              ))}

              {metric !== null && metricDef && (
                <MetricCanvasCard
                  cm={{
                    name: metric.name,
                    ...(positions.get(`metric:${metric.name}`) ?? { x: MARGIN, y: MARGIN }),
                  }}
                  metric={metricDef}
                  onMove={(x, y) =>
                    setPositions((p) => new Map(p).set(`metric:${metric.name}`, { x, y }))
                  }
                  onRemove={() => void edit({ op: "removeStatement" })}
                  selectedDims={new Set(metric.dimensions)}
                  onToggleDim={(dimension) => void edit({ op: "toggleDimension", dimension })}
                />
              )}

              {previewed !== null &&
                preview !== null &&
                previewed.map((card, i) =>
                  card.alias !== null ? null : (
                    <div
                      key={`preview-${i}`}
                      inert
                      ref={showPreviewed}
                      data-testid={`canvas-preview-${preview.tables[i].alias}`}
                      style={{
                        position: "absolute",
                        left: card.x,
                        top: card.y,
                        width: CARD_W,
                        height: CARD_HEADER_H,
                        opacity: 0.6,
                        zIndex: 15,
                      }}
                    >
                      <CanvasTableCard
                        ct={{ tableName: preview.tables[i].alias, x: 0, y: 0 }}
                        label={tableLabel(preview.tables[i].tableId, preview.tables[i].name)}
                        tbl={{ columns: card.columns }}
                        onMove={() => undefined}
                        onRemove={() => undefined}
                        onStartConnect={() => undefined}
                        selection={NOTHING_SELECTED}
                      />
                    </div>
                  ),
                )}

              {drawnTables.map((d) => {
                // The server names each ticked column by its registered name, in its own letters.
                const ticked = new Set(
                  (model === null ? [] : model.columns)
                    .filter((c) => c.alias === d.alias)
                    .map((c) => c.column.toLowerCase()),
                );
                const selected = new Set(
                  d.tbl.columns.map((c) => c.columnName).filter((c) => ticked.has(c.toLowerCase())),
                );
                const names = new Map(
                  (model === null ? [] : model.renamed)
                    .filter((r) => r.alias === d.alias)
                    .flatMap((r) =>
                      d.tbl.columns
                        .filter((c) => c.columnName.toLowerCase() === r.column.toLowerCase())
                        .map((c): [string, string[]] => [c.columnName, r.names]),
                    ),
                );
                return (
                  <CanvasTableCard
                    key={d.alias}
                    ct={{ tableName: d.alias, x: d.x, y: d.y }}
                    // Named as the schema list names it, never by its stored name.
                    label={d.tbl.alias || d.tbl.tableName}
                    alias={
                      [d.tbl.tableName, d.tbl.alias, d.tbl.sqlName].includes(d.alias)
                        ? undefined
                        : d.alias
                    }
                    tbl={d.tbl}
                    expressions={{
                      rows: d.expressions,
                      onRemove: (written) =>
                        void edit({ op: "removeExpression", alias: d.alias, sql: written }),
                    }}
                    onMove={(x, y) => setPositions((p) => new Map(p).set(d.alias, { x, y }))}
                    onRemove={() => void edit({ op: "removeTable", alias: d.alias })}
                    onStartConnect={(colName) => handleStartConnect(d.alias, colName)}
                    onPick={() => togglePick(d.alias)}
                    picked={selection.has(d.alias)}
                    onAskConnect={d.unjoined ? () => askLoose(d.alias) : undefined}
                    selection={{
                      selected,
                      names,
                      onToggle: (column) =>
                        void edit({ op: "toggleColumn", alias: d.alias, column }),
                      onSetAll: (cols) => {
                        const want = new Set(cols);
                        const flips = d.tbl.columns
                          .map((c) => c.columnName)
                          .filter((c) => want.has(c) !== selected.has(c));
                        void toggleColumns(d.alias, flips);
                      },
                    }}
                  />
                );
              })}
            </div>
          </div>

          {model !== null && model.also.length > 0 && (
            <div
              data-testid="join-canvas-also"
              style={{
                position: "absolute",
                insetInlineEnd: 12,
                bottom: 12,
                maxWidth: 380,
                maxHeight: "45%",
                overflowY: "auto",
                zIndex: 30,
                background: "var(--surface)",
                border: "1px solid var(--border)",
                borderRadius: 6,
                padding: "0.4rem 0.6rem",
                boxShadow: "0 2px 8px rgba(0,0,0,0.12)",
              }}
            >
              <Text fz="0.7rem" fw={600} c="var(--text-muted)" mb={4}>
                {t("sqlJoinCanvas.alsoInSql")}
              </Text>
              {model.also.map((a, i) => (
                <div
                  key={`${a.kind}-${i}`}
                  data-testid={`join-canvas-also-${a.kind}`}
                  style={{ marginBottom: 4 }}
                >
                  {ALSO_LABELLED.has(a.kind) && (
                    <Text span fz="0.66rem" c="var(--text-muted)" style={{ marginInlineEnd: 6 }}>
                      {t(`sqlJoinCanvas.alsoKind.${a.kind}`)}
                    </Text>
                  )}
                  <Text
                    span
                    fz="0.7rem"
                    ff="monospace"
                    style={{ whiteSpace: "pre-wrap", wordBreak: "break-word" }}
                  >
                    {a.sql}
                  </Text>
                </div>
              ))}
            </div>
          )}
        </div>
        {asked !== null && (
          <ConnectPanel
            key={`${asked.loose ?? ""}|${asked.aliases.join("|")}|${domains === null ? "" : [...domains].join("|")}`}
            ask={asked}
            domains={domains}
            cardName={cardName}
            tableName={tableLabel}
            isOnCanvas={(route) =>
              isOnCanvas(route, routeAliases(route), model === null ? [] : model.joins)
            }
            disabled={blocked}
            onPreview={setPreview}
            onAdd={addRoute}
            onClose={closePanel}
          />
        )}
      </div>
    </div>
  );
}

/** A previewed card ticks no column. */
const NOTHING_SELECTED = {
  selected: new Set<string>(),
  onToggle: () => undefined,
  onSetAll: () => undefined,
};

/** Brings a previewed card's header on screen when it is off it. */
function showPreviewed(el: HTMLDivElement | null) {
  el?.scrollIntoView({ block: "nearest", inline: "nearest" });
}

// The kinds of "also in the SQL" whose SQL does not say what it is (a clause's starts with its
// keyword: WHERE, ORDER BY ...).
const ALSO_LABELLED = new Set([
  "cte",
  "relation",
  "select",
  "on",
  "using",
  "union",
  "statement",
  "statements",
]);
