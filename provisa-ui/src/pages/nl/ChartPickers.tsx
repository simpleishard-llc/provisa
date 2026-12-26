// Copyright (c) 2026 Kenneth Stott
// Canary: 5117a520-02ed-4040-a4c6-be511a96b8a1
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2427 (4): what an answer's chart draws, for the reader to change.

import { Group, Text } from "@mantine/core";
import { useTranslation } from "react-i18next";
import { Select } from "../../components/Select";
import {
  categoryChoices,
  withCategory,
  withMeasure,
  type ChartColumns,
  type ChartShape,
} from "./answer";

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
