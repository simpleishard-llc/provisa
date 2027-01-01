// Copyright (c) 2026 Kenneth Stott
// Canary: e3a7c25d-0b86-4f19-a4d2-7c918e60fb35
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2506: "How do these connect?" on the SQL page's Canvas. The routes between the asked tables,
// as the server's one path finder (REQ-1955) answers them, each said in plain words. Pointing at
// one previews it on the Canvas; its button adds it. Nothing changes before that.

import { useEffect, useState } from "react";
import { X } from "lucide-react";
import { ActionIcon, Button, Text } from "@mantine/core";
import { useTranslation } from "react-i18next";
import { fetchTableRoutes, type TableRoute, type TableRoutes } from "../../api/admin";
import { SplitHandle } from "../../components/list/SplitHandle";
import { useResizableSize } from "../../hooks/useResizableSize";
import { isChain } from "./tableRoutes";

export interface ConnectAsk {
  /** The asked cards, by alias, and the registered table each is of. */
  aliases: string[];
  tableIds: number[];
  /** Sets of places in ``aliases`` that count as one table. */
  joined: number[][];
  /** The card asked about with the rest of the Canvas, or null for cards the reader selected. */
  loose: string | null;
}

interface ConnectPanelProps {
  ask: ConnectAsk;
  /** The domains the in-between tables are limited to, or null for no limit. */
  domains: ReadonlySet<string> | null;
  /** What the Canvas calls a card, and a table it does not draw. */
  cardName: (alias: string) => string;
  tableName: (tableId: number, name: string) => string;
  isOnCanvas: (route: TableRoute) => boolean;
  disabled: boolean;
  onPreview: (route: TableRoute | null) => void;
  onAdd: (route: TableRoute) => void;
  onClose: () => void;
}

export function ConnectPanel({
  ask,
  domains,
  cardName,
  tableName,
  isOnCanvas,
  disabled,
  onPreview,
  onAdd,
  onClose,
}: ConnectPanelProps) {
  const { t, i18n } = useTranslation();
  const [answer, setAnswer] = useState<TableRoutes | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const { ref, size, startResize, onHandleKeyDown } = useResizableSize<HTMLElement>(
    "provisa.sql.connectWidth",
    { initial: 340, min: 260, max: 640 },
  );
  // One question is one mount (the Canvas keys the panel by it), so it is asked once.
  useEffect(() => {
    const controller = new AbortController();
    fetchTableRoutes(
      {
        tables: ask.tableIds,
        domains: domains === null ? null : [...domains],
        joined: ask.joined,
      },
      controller.signal,
    ).then(setAnswer, (err: unknown) => {
      if (!controller.signal.aborted) setFailed(err instanceof Error ? err.message : String(err));
    });
    return () => controller.abort();
  }, [ask, domains]);

  const list = (names: string[]) => new Intl.ListFormat(i18n.language).format(names);
  const names = (route: TableRoute) =>
    route.tables.map((tb) =>
      tb.asked === null ? tableName(tb.tableId, tb.name) : cardName(ask.aliases[tb.asked]),
    );
  const between = (route: TableRoute, called: string[]) =>
    called.filter((_, i) => route.tables[i].asked === null);
  const title = (route: TableRoute, called: string[]) =>
    isChain(route) ? called.join(" → ") : list(called);
  const steps = (route: TableRoute, called: string[]) =>
    route.steps.map((s) =>
      t(`sqlJoinCanvas.connect.${s.cardinality === "one-to-many" ? "many" : "one"}`, {
        from: called[s.from],
        to: called[s.to],
      }),
    );
  /** What the whole route means, in one sentence. */
  const meaning = (route: TableRoute, called: string[]) => {
    const through = between(route, called);
    if (!isChain(route))
      return through.length === 0
        ? t("sqlJoinCanvas.connect.allDirect")
        : t("sqlJoinCanvas.connect.allThrough", { tables: list(through) });
    if (route.steps.length === 1) return steps(route, called)[0];
    const many = route.steps.some((s) => s.cardinality === "one-to-many");
    return t(`sqlJoinCanvas.connect.${many ? "manyThrough" : "oneThrough"}`, {
      from: called[0],
      to: called[called.length - 1],
      through: list(called.slice(1, -1)),
    });
  };

  const titles = (answer === null ? [] : answer.routes).map((r) => title(r, names(r)));
  const none = () => {
    if (answer !== null && answer.cut)
      return t("sqlJoinCanvas.connect.noneWithin", { max: answer.maxBetween });
    return t(
      domains === null ? "sqlJoinCanvas.connect.none" : "sqlJoinCanvas.connect.noneInDomains",
    );
  };

  return (
    <>
      <SplitHandle
        orientation="vertical"
        label={t("explore.resizeSide")}
        onPointerDown={startResize}
        onKeyDown={onHandleKeyDown}
        testId="connect-panel-handle"
      />
      <aside
        ref={ref}
        aria-label={t("sqlJoinCanvas.connect.ask")}
        data-testid="connect-panel"
        style={{
          width: size,
          flexShrink: 0,
          display: "flex",
          flexDirection: "column",
          overflow: "hidden",
          background: "var(--surface)",
        }}
      >
        <div
          style={{ display: "flex", alignItems: "flex-start", gap: 8, padding: "0.6rem 0.75rem" }}
        >
          <Text fz="0.82rem" fw={600} style={{ flex: 1, overflowWrap: "anywhere" }}>
            {ask.loose === null
              ? t("sqlJoinCanvas.connect.heading", { tables: list(ask.aliases.map(cardName)) })
              : t("sqlJoinCanvas.connect.headingRest", { table: cardName(ask.loose) })}
          </Text>
          <ActionIcon
            type="button"
            variant="subtle"
            size="sm"
            c="var(--text-muted)"
            aria-label={t("sqlJoinCanvas.connect.close")}
            data-testid="connect-panel-close"
            onClick={onClose}
          >
            <X size={14} />
          </ActionIcon>
        </div>
        <div
          role="status"
          style={{ overflowY: "auto", padding: "0 0.75rem 0.75rem" }}
          data-testid="connect-panel-answer"
        >
          {ask.loose !== null && (
            <Text fz="0.75rem" c="var(--text-muted)" mb={8}>
              {t("sqlCanvasTableCard.notConnectedMeans")}
            </Text>
          )}
          {answer === null && failed === null && (
            <Text fz="0.75rem" c="var(--text-muted)">
              {t("sqlJoinCanvas.connect.looking")}
            </Text>
          )}
          {failed !== null && (
            <Text fz="0.75rem" c="var(--danger, #c0392b)" data-testid="connect-panel-failed">
              {t("sqlJoinCanvas.connect.failed", { reason: failed })}
            </Text>
          )}
          {answer !== null && answer.routes.length === 0 && (
            <Text fz="0.78rem" data-testid="connect-panel-none">
              {none()}
            </Text>
          )}
          <ul style={{ listStyle: "none", margin: 0, padding: 0 }}>
            {(answer === null ? [] : answer.routes).map((route, i) => {
              const called = names(route);
              const held = isOnCanvas(route);
              // Two routes over the same tables differ in the columns they join on.
              const alike = titles.filter((other) => other === titles[i]).length > 1;
              return (
                <li
                  key={i}
                  data-testid={`connect-route-${i}`}
                  onMouseEnter={() => onPreview(route)}
                  onMouseLeave={() => onPreview(null)}
                  onFocus={() => onPreview(route)}
                  onBlur={() => onPreview(null)}
                  style={{
                    border: "1px solid var(--border)",
                    borderRadius: 6,
                    padding: "0.5rem 0.6rem",
                    marginBottom: 8,
                  }}
                >
                  <Text
                    fz="0.76rem"
                    fw={600}
                    style={{ overflowWrap: "anywhere" }}
                    data-testid={`connect-route-${i}-tables`}
                  >
                    {titles[i]}
                  </Text>
                  <Text fz="0.78rem" mt={4} data-testid={`connect-route-${i}-meaning`}>
                    {meaning(route, called)}
                  </Text>
                  {route.steps.length > 1 &&
                    steps(route, called).map((said, k) => (
                      <Text key={k} fz="0.72rem" c="var(--text-muted)" mt={2}>
                        {said}
                      </Text>
                    ))}
                  {alike &&
                    route.steps.map((s, k) => (
                      <Text
                        key={k}
                        fz="0.68rem"
                        ff="monospace"
                        c="var(--text-muted)"
                        mt={2}
                        style={{ overflowWrap: "anywhere" }}
                      >
                        {s.condition}
                      </Text>
                    ))}
                  {held ? (
                    <Text fz="0.72rem" c="var(--text-muted)" mt={6}>
                      {t("sqlJoinCanvas.connect.onCanvas")}
                    </Text>
                  ) : (
                    <Button
                      data-changes="false"
                      size="compact-xs"
                      variant="light"
                      mt={6}
                      disabled={disabled}
                      onClick={() => onAdd(route)}
                      data-testid={`connect-route-${i}-add`}
                    >
                      {t("sqlJoinCanvas.connect.add")}
                    </Button>
                  )}
                </li>
              );
            })}
          </ul>
          {answer !== null && answer.cut && answer.routes.length > 0 && (
            <Text fz="0.72rem" c="var(--text-muted)" data-testid="connect-panel-cut">
              {t("sqlJoinCanvas.connect.cut")}
            </Text>
          )}
        </div>
      </aside>
    </>
  );
}
