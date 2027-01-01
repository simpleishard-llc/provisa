// Copyright (c) 2026 Kenneth Stott
// Canary: 847d6d54-28f9-461a-892d-e92fdb63f41a
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 16: an empty list or panel says what to do next with the one button that does it.
// To a viewer who cannot act it names, in one line, who can, in place of the button. A list a
// filter emptied offers to undo the filter (`undoNarrowingAction`, emptyStateAction.ts). Every
// empty list and panel is drawn here (emptyStateGuard.test.ts). One names several places to act
// instead of a button: the empty Favorites (amended 2026-12-30).

import type { ReactNode } from "react";
import { Button, Stack, Text } from "@mantine/core";

/** The one button that does what the empty state says to do next. */
export interface EmptyStateAction {
  label: ReactNode;
  onClick: () => void;
}

export type EmptyStateProps = {
  /** What to do next. */
  message: ReactNode;
  testId?: string;
} & (
  | { action: EmptyStateAction; readOnlyReason?: never }
  | {
      /** For a viewer who cannot act: who can. */
      readOnlyReason: ReactNode;
      action?: never;
    }
  | {
      /** The message names the several places where it is done, and no one button does it. */
      actedOnElsewhere: true;
      action?: never;
      readOnlyReason?: never;
    }
);

export function EmptyState({ message, action, readOnlyReason, testId }: EmptyStateProps) {
  return (
    <Stack align="center" gap="xs" py="md" data-testid={testId} data-empty-state>
      <Text size="sm" c="dimmed" ta="center">
        {message}
      </Text>
      {action !== undefined ? (
        <Button
          size="xs"
          variant="light"
          onClick={action.onClick}
          data-testid={testId === undefined ? undefined : `${testId}-action`}
        >
          {action.label}
        </Button>
      ) : readOnlyReason === undefined ? null : (
        <Text
          size="xs"
          c="dimmed"
          ta="center"
          data-testid={testId === undefined ? undefined : `${testId}-reason`}
        >
          {readOnlyReason}
        </Text>
      )}
    </Stack>
  );
}
