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
import { Box, Group, Loader, Paper, SegmentedControl, Stack, Text } from "@mantine/core";
import { useTranslation } from "react-i18next";
import { Tip } from "../../components/Tip";
import {
  TOP_LIMIT,
  barsOf,
  chartShape,
  formatCell,
  type Answer,
  type ChartShape,
  type Rows,
} from "./answer";
import { HowAnswered } from "./HowAnswered";
import { ResultTable } from "./ResultTable";

/** The server's route names (its audit log's), in the reader's words. */
const ROUTE_KEYS: Readonly<Record<string, string>> = {
  direct: "nlPage.routeDirect",
  engine: "nlPage.routeEngine",
  cache: "nlPage.routeCache",
};

function AnswerChart({ rows: { rows }, shape }: { rows: Rows; shape: ChartShape }) {
  const { t } = useTranslation();
  const shown = rows.slice(0, TOP_LIMIT);
  const bars = barsOf(shown.map((r) => r[shape.measure]));
  return (
    <Stack gap={8} data-testid="nl-answer-chart">
      <Text size="xs" c="dimmed">
        {t("nlPage.chartOf", { measure: shape.measure, category: shape.category })}
      </Text>
      <Stack component="ul" gap={8} m={0} p={0} className="nl-chart nl-scroll">
        {shown.map((row, i) => {
          const bar = bars[i];
          return (
            <li key={i} className="nl-chart__row" data-testid="nl-answer-bar">
              <Text size="sm" truncate>
                {formatCell(row[shape.category])}
              </Text>
              <Box className="nl-chart__track" aria-hidden>
                {bar && (
                  <Box
                    className="nl-chart__bar"
                    style={{ insetInlineStart: `${bar.start}%`, width: `${bar.length}%` }}
                  />
                )}
              </Box>
              <Text size="sm" className="nl-chart__value">
                {formatCell(row[shape.measure])}
              </Text>
            </li>
          );
        })}
      </Stack>
      {rows.length > TOP_LIMIT && (
        <Text size="xs" c="dimmed">
          {t("nlPage.showingRows", { shown: TOP_LIMIT, total: rows.length })}
        </Text>
      )}
    </Stack>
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

export function AnswerCard({ question, answer }: { question: string; answer: Answer }) {
  const { t } = useTranslation();
  // The reader's own choice for this answer; until then its shape decides. The page gives each
  // question a card of its own, so the next answer starts from its shape again.
  const [chosen, setChosen] = useState<"chart" | "table" | null>(null);
  const rows = answer.state === "answered" ? answer.rows : null;
  const shape = rows && chartShape(rows);
  const view = shape ? (chosen ?? "chart") : "table";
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
          <Tip text={shape ? null : t("nlPage.chartNeeds")}>
            <span style={{ marginInlineStart: "auto" }}>
              <SegmentedControl
                size="xs"
                aria-label={t("nlPage.answerView")}
                value={view}
                onChange={(v) => setChosen(v as "chart" | "table")}
                data={[
                  { value: "chart", label: t("nlPage.chart"), disabled: !shape },
                  { value: "table", label: t("nlPage.table") },
                ]}
                data-testid="nl-answer-view"
              />
            </span>
          </Tip>
        )}
      </Group>
      <div className="nl-answer__body">
        <div className="nl-answer__result">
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
            (rows && shape && view === "chart" ? (
              <AnswerChart rows={rows} shape={shape} />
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
