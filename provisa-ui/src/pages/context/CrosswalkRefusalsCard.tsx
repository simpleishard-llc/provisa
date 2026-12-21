// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 04d4112c-2f13-4714-b9de-d6cbca1fd8b0
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useTranslation } from "react-i18next";
import { Group, Stack, Text } from "@mantine/core";
import { fetchCrosswalkRefusals } from "../../api/entities";
import { Body, HealthCard } from "./ContextHealthCards";
import { useViewRead } from "./healthReads";

/** REQ-2281 (amended 2026-12-20, THE MDM ADAPTER IS BACK IN SCOPE): each cross-reference row an
 * entity's adapter refused -- no golden id, a source system no mapping names, a key text that does
 * not decode, a decoded key holding no row -- with its table, system, key text and golden id,
 * listed when in a domain the viewer reaches and read whole; the rest counted. */
export function CrosswalkRefusalsCard() {
  const { t } = useTranslation();
  const read = useViewRead(fetchCrosswalkRefusals);
  return (
    <HealthCard title={t("contextHealth.crosswalkTitle")} testId="health-crosswalk">
      <Body read={read} testId="health-crosswalk">
        {({ refusals, hidden_count }) => (
          <Stack gap={4}>
            <Group justify="space-between" wrap="nowrap" gap="sm">
              <Text size="sm">{t("contextHealth.crosswalkCount")}</Text>
              <Text size="sm" fw={600} data-testid="health-crosswalk-total">
                {refusals.length + hidden_count}
              </Text>
            </Group>
            {refusals.map((row, i) => (
              <Stack key={i} gap={0} data-testid={`health-crosswalk-row-${i}`}>
                <Text size="sm" fw={500}>
                  {t("contextHealth.crosswalkRow", {
                    entity: row.entity,
                    domain: row.domain_id,
                    table: row.table_name,
                    system: row.system ?? "",
                    key: row.key_text ?? "",
                  })}
                </Text>
                <Text size="xs" c="dimmed">
                  {t(`contextHealth.crosswalkReason.${row.reason}`, {
                    golden: row.golden_id ?? "",
                  })}
                </Text>
              </Stack>
            ))}
            {hidden_count > 0 && (
              <Text size="xs" c="dimmed" data-testid="health-crosswalk-hidden">
                {t("contextViews.hiddenPlaces", { count: hidden_count })}
              </Text>
            )}
          </Stack>
        )}
      </Body>
    </HealthCard>
  );
}
