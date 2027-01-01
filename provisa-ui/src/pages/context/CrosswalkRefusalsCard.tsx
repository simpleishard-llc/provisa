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
import { Stack, Text } from "@mantine/core";
import { fetchCrosswalkRefusals } from "../../api/entities";
import { Body, CountLine, HealthCard } from "./HealthCard";
import { useViewRead } from "./healthReads";

/** REQ-2281: a row whose entity is empty names none (its reason is unknown_entity). */
const rowLabel = (entity: string | null) =>
  entity ? "contextHealth.crosswalkRow" : "contextHealth.crosswalkRowNoEntity";

/** REQ-2281 (amended 2026-12-24, ONE CANONICAL MDM TABLE): each row of a table marked as an MDM
 * mapping that is not applied, with its table, the record it names, why and its master id, listed
 * when in a domain the viewer reaches and read whole; the rest counted. */
export function CrosswalkRefusalsCard() {
  const { t } = useTranslation();
  const read = useViewRead(fetchCrosswalkRefusals);
  return (
    <HealthCard title={t("contextHealth.crosswalkTitle")} testId="health-crosswalk">
      <Body read={read} testId="health-crosswalk">
        {({ refusals, hidden_count }) => (
          <Stack gap={4}>
            <CountLine
              label={t("contextHealth.crosswalkCount")}
              count={refusals.length + hidden_count}
              testId="health-crosswalk-total"
            />
            {refusals.map((row, i) => (
              <Stack key={i} gap={0} data-testid={`health-crosswalk-row-${i}`}>
                <Text size="sm" fw={500}>
                  {t(rowLabel(row.entity), {
                    entity: row.entity,
                    domain: row.domain_id,
                    table: row.table_name,
                    record: row.record,
                  })}
                </Text>
                <Text size="xs" c="dimmed">
                  {t(`contextHealth.crosswalkReason.${row.reason}`, {
                    master: row.master_id ?? "",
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
