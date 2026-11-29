// Copyright (c) 2026 Kenneth Stott
// Canary: 7d3a1e58-9c42-4b06-a1f7-2e8b5c0d9a63
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2368: what the canvas of a graph over its node cap says -- how many it holds against the cap,
// and the two ways down: fewer domains (the navbar's domain filter), or the view's own filter. One
// hint for every graph that adopts the cap (the ERD, lineage, the ontology 2D and 3D).

import { Button, Group, Text } from "@mantine/core";

export function OverCapHint({
  message,
  domainsLabel,
  filterLabel,
  onDomains,
  onFilter,
  testId,
}: {
  message: string;
  domainsLabel: string;
  filterLabel: string;
  /** Opens the domain filter; absent where the page offers none. */
  onDomains: (() => void) | null;
  /** Moves to the view's filter; absent where the view offers none (a snippet). */
  onFilter: (() => void) | null;
  /** The view's name in its test ids: `<testId>-over-cap-message`, `-domains`, `-filter`. */
  testId: string;
}) {
  return (
    <>
      <Text size="sm" data-testid={`${testId}-over-cap-message`}>
        {message}
      </Text>
      <Group gap="xs">
        {onDomains !== null && (
          <Button
            size="compact-sm"
            variant="default"
            onClick={onDomains}
            data-testid={`${testId}-over-cap-domains`}
          >
            {domainsLabel}
          </Button>
        )}
        {onFilter !== null && (
          <Button
            size="compact-sm"
            variant="default"
            onClick={onFilter}
            data-testid={`${testId}-over-cap-filter`}
          >
            {filterLabel}
          </Button>
        )}
      </Group>
    </>
  );
}
