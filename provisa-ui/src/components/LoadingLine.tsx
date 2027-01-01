// Copyright (c) 2026 Kenneth Stott
// Canary: c82049b4-c7f9-47f5-9ac4-6462ec9f85f3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { Group, Loader, Text } from "@mantine/core";

/** A part of a page still loading: a spinner and what is being read, on one line where the part
 *  will stand. A whole page or tab is `PageLoading`. */
export function LoadingLine({ message }: { message: string }) {
  return (
    <Group gap="xs" wrap="nowrap" py="xs" data-testid="loading-line">
      <Loader size="xs" />
      <Text size="sm" c="dimmed">
        {message}
      </Text>
    </Group>
  );
}
