// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 0b9fd5a9-ed41-4cd0-aa64-92cf899a0185
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2259: what every Context Health card is made of -- its frame, its read's states, and the one
// row its counts are drawn in.

import type { ReactNode } from "react";
import { Alert, Box, Card, Group, Loader, Stack, Text, Title } from "@mantine/core";
import { EntityPageLink } from "../../components/EntityLink";
import type { Read } from "./healthReads";

export function HealthCard({
  title,
  testId,
  children,
}: {
  title: string;
  testId: string;
  children: ReactNode;
}) {
  return (
    <Card withBorder padding="md" radius="md" data-testid={testId}>
      <Stack gap="xs">
        <Title order={5}>{title}</Title>
        {children}
      </Stack>
    </Card>
  );
}

/** The card's body once ``read`` is in: a loader until then, the refusal if it failed. */
export function Body<T>({
  read,
  testId,
  children,
}: {
  read: Read<T>;
  testId: string;
  children: (value: T) => ReactNode;
}) {
  if (read.state === "loading") return <Loader size="xs" />;
  if (read.state === "failed") {
    return (
      <Alert color="red" p="xs" data-testid={`${testId}-error`}>
        {read.error}
      </Alert>
    );
  }
  return <>{children(read.value)}</>;
}

/** The one row every count of these cards is drawn in: the label gives way, wrapping and breaking a
 * long name inside its own line; the count never shrinks, wraps or is clipped. ``phrase``: the
 * count is a sentence of its own ("3 differences waiting"), which takes the next line where the
 * label leaves it no room. */
export function CountedRow({
  label,
  count,
  indent,
  phrase,
}: {
  label: ReactNode;
  count: ReactNode;
  indent?: boolean;
  phrase?: boolean;
}) {
  return (
    <Group
      justify="space-between"
      wrap={phrase ? "wrap" : "nowrap"}
      gap={phrase ? "0 sm" : "sm"}
      pl={indent ? "sm" : undefined}
    >
      <Box miw={0} style={{ overflowWrap: "anywhere" }}>
        {label}
      </Box>
      <Box display="flex" flex="none" style={{ whiteSpace: "nowrap" }} data-count-cell>
        {count}
      </Box>
    </Group>
  );
}

/** A counted signal: its label and its number, unlinked. */
export function CountLine({
  label,
  count,
  testId,
}: {
  label: string;
  count: number;
  testId: string;
}) {
  return (
    <CountedRow
      label={<Text size="sm">{label}</Text>}
      count={
        <Text size="sm" fw={600} data-testid={testId}>
          {count}
        </Text>
      }
    />
  );
}

/** One counted signal: its label and its number, the number linked to ``href``. */
export function CountRow({
  label,
  count,
  href,
  testId,
}: {
  label: string;
  count: number;
  href: string;
  testId: string;
}) {
  return (
    <CountedRow
      label={<Text size="sm">{label}</Text>}
      count={
        <Text size="sm" fw={600}>
          <EntityPageLink href={href} testId={testId}>
            {count}
          </EntityPageLink>
        </Text>
      }
    />
  );
}
