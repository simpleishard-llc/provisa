// Copyright (c) 2026 Kenneth Stott
// Canary: ddd69cde-c3f0-4458-814e-64c9c0eecab2
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2459: a line drawing several relationships of one name, chosen: which of them to open. Each is
// named by the two columns it joins, and opens as a line of its own does.

import { useTranslation } from "react-i18next";
import { Button, CloseButton, Group, Stack, Text } from "@mantine/core";
import type { Relationship } from "../../types/admin";
import { relationshipEnds } from "./erd-relationship-ends";

export function ErdLineChoice({
  relationships,
  onChoose,
  onClose,
}: {
  relationships: Relationship[];
  onChoose: (id: string) => void;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  return (
    <Stack gap={4} className="erd-stage__tray" data-testid="erd-line-choice">
      <Group gap="xs" wrap="nowrap" justify="space-between">
        <Text size="xs" fw={600}>
          {t("erdModal.lineChoice", { count: relationships.length })}
        </Text>
        <CloseButton size="xs" aria-label={t("erdModal.lineChoiceClose")} onClick={onClose} />
      </Group>
      {relationships.map((r) => (
        <Button
          key={r.id}
          size="compact-xs"
          variant="default"
          justify="flex-start"
          onClick={() => onChoose(String(r.id))}
          data-testid={`erd-line-choice-${r.id}`}
        >
          <span dir="ltr">{relationshipEnds(r)}</span>
        </Button>
      ))}
    </Stack>
  );
}
