// Copyright (c) 2026 Kenneth Stott
// Canary: 1f7c3a9e-6b24-4d81-a5e0-3c92b8d74f16
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2465 (ONE CHART WIDGET, TWO SOURCES): rows as a chart or a table, the same for a part of the
// agent's answer and for a source a data widget reads itself.

import { useState } from "react";
import { createPortal } from "react-dom";
import { SegmentedControl, Stack, Text } from "@mantine/core";
import { useTranslation } from "react-i18next";
import type { AgentResultValue } from "../../hooks/useMcpChat";
import { AnswerChart } from "../../pages/nl/AnswerChart";
import { ChartPickers } from "../../pages/nl/ChartPickers";
import { ResultTable } from "../../pages/nl/ResultTable";
import { chartColumns, chartShape, opensAsChart } from "../../pages/nl/answer";
import { TOP_LIMIT } from "../../pages/nl/bars";
import type { ChartChoice } from "./pageValues";
import "../../pages/nl/nl.css";

export type RowsResult = Extract<AgentResultValue, { type: "rows" }>;

export function PartOfRows({ result }: { result: AgentResultValue }) {
  const { t } = useTranslation();
  if (!result.made_by?.truncated) return null;
  return (
    <Text size="xs" c="dimmed" mt={4} data-testid="agent-rows-part">
      {t("agents.partOfRows", {
        shown: (result as RowsResult).value.length,
        total: result.made_by.total_rows,
      })}
    </Text>
  );
}

/** The columns the reader is served that the rows leave out (REQ-2427), where the query's account
 *  names any. */
export function LeftOutColumns({ result }: { result: AgentResultValue }) {
  const { t, i18n } = useTranslation();
  const tables = result.made_by?.detail?.how?.left_out;
  if (!tables || tables.length === 0) return null;
  const list = (names: string[]) => new Intl.ListFormat(i18n.language).format(names);
  const columns =
    tables.length === 1
      ? list(tables[0].columns)
      : list(
          tables.map((of) =>
            t("nlPage.leftOutOf", { table: of.table, columns: of.columns.join(", ") }),
          ),
        );
  return (
    <Text size="xs" c="dimmed" mt={4} data-testid="agent-columns-left-out">
      {t("nlPage.leftOut", { columns })}
    </Text>
  );
}

/** Rows as a chart. `tableSwitch`: the reader has a table of them too, which is what rows a chart
 *  does not suit open as; without it they are a chart wherever one can be drawn. */
export function RowsChart({
  result,
  tableSwitch,
  controls,
  kept = { view: null, shape: null },
  onChoose,
}: {
  result: RowsResult;
  tableSwitch: boolean;
  /** Where its card's heading row holds controls, which the switch is drawn in; null only until the
   *  card is first in the page. */
  controls: HTMLElement | null;
  /** What the reader chose when they last saw it. */
  kept?: ChartChoice;
  onChoose?: (choice: ChartChoice) => void;
}) {
  const { t } = useTranslation();
  // The view chosen is of these columns: other ones open as they suit.
  const [choice, setChoice] = useState(kept);
  const { shape: chosen, view } = choice;
  const choose = (change: Partial<ChartChoice>) => {
    const next = { ...choice, ...change };
    setChoice(next);
    onChoose?.(next);
  };
  const rows = { columns: result.columns, rows: result.value };
  const columns = chartColumns(rows);
  const of = result.columns.join("\n");
  const suits = columns !== null && (!tableSwitch || opensAsChart(rows, columns));
  const as =
    columns === null
      ? "table"
      : view !== null && view.of === of
        ? view.as
        : suits
          ? "chart"
          : "table";
  // The reader's choice stands while an update still has its columns.
  const holds =
    chosen !== null &&
    columns !== null &&
    columns.measures.includes(chosen.measure) &&
    columns.categories.includes(chosen.category);
  const shape = columns === null ? null : holds ? chosen : chartShape(columns);
  // Offered only where there is a chart to switch to.
  const switched = tableSwitch && columns !== null && rows.rows.length > 0;
  return (
    <Stack gap="sm">
      {switched &&
        controls !== null &&
        createPortal(
          <SegmentedControl
            ms="auto"
            size="xs"
            aria-label={t("nlPage.answerView")}
            value={as}
            onChange={(v) => choose({ view: { of, as: v as "chart" | "table" } })}
            data={[
              { value: "chart", label: t("nlPage.chart") },
              { value: "table", label: t("nlPage.table") },
            ]}
            data-testid="agent-answer-view"
          />,
          controls,
        )}
      {as === "chart" && columns !== null && shape !== null ? (
        <>
          <ChartPickers
            columns={columns}
            shape={shape}
            onChange={(next) => choose({ shape: next })}
          />
          <AnswerChart rows={rows.rows} type="bar" {...shape} limit={TOP_LIMIT} />
        </>
      ) : (
        <ResultTable
          result={rows}
          madeBy={result.made_by}
          kept={choice.table}
          onChoose={(table) => choose({ table })}
        />
      )}
      <LeftOutColumns result={result} />
      <PartOfRows result={result} />
    </Stack>
  );
}
