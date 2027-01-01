// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 4210095e-fd5a-4ddc-9e6d-9c4db6d27777
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Alert, Button, Group, Stack, Text } from "@mantine/core";
import { usePendingPress } from "../../components/form/usePendingPress";
import {
  decideHeldHubRow,
  fetchHeldHubRows,
  type HeldDecision,
  type HeldHubRow,
} from "../../api/entities";
import { Body, CountLine, HealthCard } from "./HealthCard";
import { useViewRead } from "./healthReads";

const T = "health-held";
/** The identifiers of one kind listed before the rest are counted. */
const LISTED = 5;

/** The identifiers held, by the domain and the kind they are gathered from. */
function gathered(row: HeldHubRow) {
  const groups = new Map<string, { domain: string; kind: string; values: string[] }>();
  for (const { domain_id: domain, key_space: kind, raw_value } of row.identifiers) {
    const key = JSON.stringify([domain, kind]);
    const group = groups.get(key) ?? { domain, kind, values: [] };
    group.values.push(raw_value);
    groups.set(key, group);
  }
  return [...groups.values()];
}

/** REQ-2375: one held hub row: what it would gather, why it is held, and the steward's choice, which
 * may be changed. ``onDecided``: the list is read again. */
function HeldRow({
  row,
  index,
  onDecided,
}: {
  row: HeldHubRow;
  index: number;
  onDecided: () => void;
}) {
  const { t } = useTranslation();
  const [error, setError] = useState<string | null>(null);
  const settled = (outcome: { ok: true } | { ok: false; error: unknown }) => {
    if (outcome.ok) {
      setError(null);
      onDecided();
    } else {
      setError(outcome.error instanceof Error ? outcome.error.message : String(outcome.error));
    }
  };
  const decide = (decision: HeldDecision) => () =>
    decideHeldHubRow(row.entity, row.hub_key, decision);
  const release = usePendingPress(decide("release"), settled);
  const apart = usePendingPress(decide("apart"), settled);
  const names = [...new Set(row.domains.flatMap((d) => (d.name === null ? [] : [d.name])))];
  return (
    <Stack gap={2} data-testid={`${T}-row-${index}`}>
      <Text size="sm" fw={500} style={{ overflowWrap: "anywhere" }}>
        {t("contextHealth.heldRow", {
          entity: row.entity,
          domains: row.domains.map((d) => d.domain_id).join(", "),
        })}
      </Text>
      {names.length > 0 && (
        <Text size="xs" style={{ overflowWrap: "anywhere" }}>
          {names.join(", ")}
        </Text>
      )}
      <Text size="xs" c="dimmed">
        {t("contextHealth.heldSize", { size: row.size, limit: row.size_limit })}
      </Text>
      {gathered(row).map(({ domain, kind, values }) => (
        <Text
          key={`${domain} ${kind}`}
          size="xs"
          c="dimmed"
          style={{ overflowWrap: "anywhere" }}
          data-testid={`${T}-identifiers-${index}`}
        >
          {t("contextHealth.heldIdentifiers", {
            domain,
            kind,
            values: values.slice(0, LISTED).join(", "),
          })}
          {values.length > LISTED &&
            ` ${t("contextHealth.relationshipsMore", { count: values.length - LISTED })}`}
        </Text>
      ))}
      <Group justify="space-between" gap="xs">
        <Text size="xs" fw={500} data-testid={`${T}-decision-${index}`}>
          {t(`contextHealth.heldDecision.${row.decision ?? "waiting"}`)}
        </Text>
        <Group gap="xs">
          <Button
            size="xs"
            variant="default"
            onClick={release.press}
            loading={release.busy}
            disabled={row.decision === "release" || apart.busy}
            data-testid={`${T}-release-${index}`}
          >
            {t("contextHealth.heldRelease")}
          </Button>
          <Button
            size="xs"
            variant="default"
            onClick={apart.press}
            loading={apart.busy}
            disabled={row.decision === "apart" || release.busy}
            data-testid={`${T}-apart-${index}`}
          >
            {t("contextHealth.heldApart")}
          </Button>
        </Group>
      </Group>
      {error !== null && (
        <Alert color="red" p="xs" data-testid={`${T}-decide-error-${index}`}>
          {error}
        </Alert>
      )}
    </Stack>
  );
}

/** REQ-2375: each hub row held for a steward in place of being merged, as it would grow past its
 * entity's size limit or gather two identifiers of one kind from one domain; released or kept apart
 * here. Those waiting are counted, with the ones the viewer may not be shown; a decided one stays
 * listed, so that the choice can be changed. */
export function HeldHubRowsCard() {
  const { t } = useTranslation();
  const [decided, setDecided] = useState(0);
  const read = useViewRead(fetchHeldHubRows, decided);
  return (
    <HealthCard title={t("contextHealth.heldTitle")} testId={T}>
      <Body read={read} testId={T}>
        {({ held, hidden_count }) => (
          <Stack gap="xs">
            <CountLine
              label={t("contextHealth.heldCount")}
              count={held.filter((row) => row.decision === null).length + hidden_count}
              testId={`${T}-total`}
            />
            {held.length > 0 && (
              <Text size="xs" c="dimmed">
                {t("contextHealth.heldHint")}
              </Text>
            )}
            {held.map((row, i) => (
              <HeldRow
                key={`${row.entity} ${row.hub_key}`}
                row={row}
                index={i}
                onDecided={() => setDecided((n) => n + 1)}
              />
            ))}
            {hidden_count > 0 && (
              <Text size="xs" c="dimmed" data-testid={`${T}-hidden`}>
                {t("contextViews.hiddenPlaces", { count: hidden_count })}
              </Text>
            )}
          </Stack>
        )}
      </Body>
    </HealthCard>
  );
}
