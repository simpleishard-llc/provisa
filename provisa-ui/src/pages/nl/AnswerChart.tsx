// Copyright (c) 2026 Kenneth Stott
// Canary: eb65c909-5b34-4020-9035-c61897ea2d32
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2427 (4): rows drawn as a chart: one measure by one category, a bar for each row.

import { Box, Stack, Text } from "@mantine/core";
import { useTranslation } from "react-i18next";
import type { Rows } from "./answer";
import { barsOf, formatCell } from "./bars";

export type ChartType = "bar";

export interface AnswerChartProps {
  rows: Rows["rows"];
  type: ChartType;
  category: string;
  measure: string;
  /** The most rows drawn, from the first. */
  limit: number;
}

export function AnswerChart({ rows, type, category, measure, limit }: AnswerChartProps) {
  const { t } = useTranslation();
  const shown = rows.slice(0, limit);
  const bars = barsOf(shown.map((r) => r[measure]));
  return (
    <Stack gap={8} data-testid="nl-answer-chart" data-chart-type={type}>
      <Stack
        component="ul"
        gap={8}
        m={0}
        p={0}
        className="nl-chart nl-scroll"
        aria-label={t("nlPage.chartOf", { measure, category })}
      >
        {shown.map((row, i) => {
          const bar = bars[i];
          return (
            <li key={i} className="nl-chart__row" data-testid="nl-answer-bar">
              <Text size="sm" truncate>
                {formatCell(row[category])}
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
                {formatCell(row[measure])}
              </Text>
            </li>
          );
        })}
      </Stack>
      {rows.length > limit && (
        <Text size="xs" c="dimmed">
          {t("nlPage.showingRows", { shown: limit, total: rows.length })}
        </Text>
      )}
    </Stack>
  );
}
