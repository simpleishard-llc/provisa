// Copyright (c) 2026 Kenneth Stott
// Canary: 5117a520-02ed-4040-a4c6-be511a96b8a1
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2427 (4): the answer, first on the page: the question as its title, how many rows, how long
// and by which route, and the result as a chart or a table.

import { useState } from "react";
import { Group, Loader, Paper, SegmentedControl, Stack, Text } from "@mantine/core";
import { useTranslation } from "react-i18next";
import { Select } from "../../components/Select";
import {
  TOP_LIMIT,
  categoryChoices,
  chartColumns,
  chartShape,
  opensAsChart,
  withCategory,
  withMeasure,
  type Answer,
  type ChartColumns,
  type ChartShape,
  type Target,
} from "./answer";
import { AnswerChart } from "./AnswerChart";
import { HowAnswered } from "./HowAnswered";
import { QueryCommands } from "./QueryCommands";
import { ResultTable } from "./ResultTable";
import { HOVER_BAR_HOST } from "../../components/HoverBar";

/** The server's route names (its audit log's), in the reader's words. */
const ROUTE_KEYS: Readonly<Record<string, string>> = {
  direct: "nlPage.routeDirect",
  engine: "nlPage.routeEngine",
  cache: "nlPage.routeCache",
};

/** What the chart draws: the number and the column it is drawn by, each a picker where the answer has another. */
export function ChartPickers({
  columns,
  shape,
  onChange,
}: {
  columns: ChartColumns;
  shape: ChartShape;
  onChange: (shape: ChartShape) => void;
}) {
  const { t } = useTranslation();
  const categories = categoryChoices(columns);
  if (columns.measures.length === 1 && categories.length === 1)
    return (
      <Text size="xs" c="dimmed">
        {t("nlPage.chartOf", { measure: shape.measure, category: shape.category })}
      </Text>
    );
  return (
    <Group gap="sm">
      <Select
        size="xs"
        label={t("nlPage.chartMeasure")}
        data={columns.measures}
        value={shape.measure}
        allowDeselect={false}
        onChange={(measure) => measure !== null && onChange(withMeasure(shape, measure))}
        data-testid="nl-chart-measure"
      />
      <Select
        size="xs"
        label={t("nlPage.chartCategory")}
        data={categories}
        value={shape.category}
        allowDeselect={false}
        onChange={(category) =>
          category !== null && onChange(withCategory(shape, category, columns))
        }
        data-testid="nl-chart-category"
      />
    </Group>
  );
}

function AnswerFacts({ answer }: { answer: Extract<Answer, { state: "answered" }> }) {
  const { t, i18n } = useTranslation();
  const { branch, rows, redirect } = answer;
  const count = rows ? rows.rows.length : redirect?.row_count;
  const ms = branch.elapsed_ms;
  const route = branch.route;
  const facts = [
    count !== undefined && t("nlPage.rowCount", { count }),
    typeof ms === "number" &&
      new Intl.NumberFormat(i18n.language, { style: "unit", unit: "millisecond" }).format(ms),
    route &&
      route
        .split(",")
        .map((r) => (r in ROUTE_KEYS ? t(ROUTE_KEYS[r]) : r))
        .join(", "),
  ].filter(Boolean);
  return (
    <Text size="sm" c="dimmed" data-testid="nl-answer-facts">
      {facts.join(" · ")}
    </Text>
  );
}

export function AnswerCard({
  question,
  answer,
  onOpen,
}: {
  question: string;
  answer: Answer;
  onOpen: (target: Target, query: string) => void;
}) {
  const { t } = useTranslation();
  // The reader's own choices for this answer; until then its columns decide. The page gives each
  // question a card of its own, so the next answer starts from its columns again.
  const [chosenView, setChosenView] = useState<"chart" | "table" | null>(null);
  const [chosenShape, setChosenShape] = useState<ChartShape | null>(null);
  const rows = answer.state === "answered" ? answer.rows : null;
  const columns = rows && chartColumns(rows);
  const shape = columns && (chosenShape ?? chartShape(columns));
  const view =
    columns && rows ? (chosenView ?? (opensAsChart(rows, columns) ? "chart" : "table")) : "table";
  return (
    <Paper
      component="section"
      withBorder
      radius="md"
      aria-label={t("nlPage.answer")}
      aria-busy={answer.state === "working"}
      data-testid="nl-answer"
    >
      <Group gap="sm" px="md" py="sm" className="nl-card__head">
        <Text component="h3" fw={600} m={0} data-testid="nl-answer-title">
          {question.charAt(0).toLocaleUpperCase() + question.slice(1)}
        </Text>
        {answer.state === "answered" && <AnswerFacts answer={answer} />}
        {rows && rows.rows.length > 0 && (
          <Group gap="xs" ms="auto">
            {!columns && (
              <Text size="xs" c="dimmed" data-testid="nl-answer-no-chart">
                {t("nlPage.chartNeeds")}
              </Text>
            )}
            <SegmentedControl
              size="xs"
              aria-label={t("nlPage.answerView")}
              value={view}
              onChange={(v) => setChosenView(v as "chart" | "table")}
              data={[
                { value: "chart", label: t("nlPage.chart"), disabled: !columns },
                { value: "table", label: t("nlPage.table") },
              ]}
              data-testid="nl-answer-view"
            />
          </Group>
        )}
      </Group>
      <div className="nl-answer__body">
        {/* REQ-2431: the answer's query's commands float over the result. */}
        <div className={`nl-answer__result ${HOVER_BAR_HOST}`}>
          {answer.state === "answered" && answer.branch.query && (
            <QueryCommands
              target={answer.target}
              query={answer.branch.query}
              onOpen={onOpen}
              label={t("nlPage.answerCommands")}
              copyTestId="nl-answer-copy"
              openTestId="nl-answer-open"
            />
          )}
          {answer.state === "working" && (
            <Group gap={8} role="status">
              <Loader size="xs" />
              <Text size="sm" c="dimmed">
                {t("nlPage.answering")}
              </Text>
            </Group>
          )}
          {answer.state === "none" && (
            <Text size="sm" c="dimmed" data-testid="nl-answer-none">
              {answer.reason ?? t("nlPage.noAnswer")}
            </Text>
          )}
          {answer.state === "answered" &&
            (rows && columns && shape && view === "chart" ? (
              <Stack gap="sm">
                <ChartPickers columns={columns} shape={shape} onChange={setChosenShape} />
                <AnswerChart rows={rows.rows} type="bar" {...shape} limit={TOP_LIMIT} />
              </Stack>
            ) : (
              <ResultTable result={answer.branch.result} />
            ))}
        </div>
        {answer.state === "answered" && answer.branch.how && (
          <HowAnswered how={answer.branch.how} />
        )}
      </div>
    </Paper>
  );
}
