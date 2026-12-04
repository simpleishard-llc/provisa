// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 8c4e2a17-6f93-4b05-a2d8-e71b3c9f5064
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 rule 8: a count of table relationships that opens its list -- each one the viewer reads
// linked to its relationship, each one it does not counted.

import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Button, Popover, Stack, Text } from "@mantine/core";
import { EntityLink } from "../EntityLink";

export function RelationshipListCount({
  count,
  relationships,
  testId,
}: {
  /** Every relationship counted, read or not. */
  count: number;
  /** The relationships the viewer reads, by id. */
  relationships: string[];
  testId: string;
}) {
  const { t } = useTranslation();
  const [opened, setOpened] = useState(false);
  const hidden = count - relationships.length;
  return (
    <Popover opened={opened} onChange={setOpened} withArrow shadow="md" position="bottom-end">
      <Popover.Target>
        <Button
          variant="subtle"
          size="compact-sm"
          fw={600}
          // Flush with the plain counts beside it: no padding or height of its own.
          px={0}
          h="auto"
          onClick={() => setOpened((o) => !o)}
          data-testid={testId}
        >
          {count}
        </Button>
      </Popover.Target>
      <Popover.Dropdown data-testid={`${testId}-list`}>
        <Stack gap={2}>
          {relationships.map((rid) => (
            <Text key={rid} size="xs">
              <EntityLink kind="relationship" id={rid} testId={`${testId}-${rid}`}>
                {rid}
              </EntityLink>
            </Text>
          ))}
          {hidden > 0 && (
            <Text size="xs" c="dimmed" data-testid={`${testId}-hidden`}>
              {t("contextViews.hiddenPlaces", { count: hidden })}
            </Text>
          )}
        </Stack>
      </Popover.Dropdown>
    </Popover>
  );
}
