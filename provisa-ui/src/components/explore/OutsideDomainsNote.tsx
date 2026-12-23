// Copyright (c) 2026 Kenneth Stott
// Canary: 22cd1e0c-6a01-43fc-b851-ca5b5940977d
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2376 (amended 2026-12-23): what the reader typed that is outside the domains they selected:
// each domain, the names of it, and a button that selects it. No error, and nothing is selected
// until the button is pressed.

import { useTranslation } from "react-i18next";
import { Alert, Button, Group, Text } from "@mantine/core";
import { useDomainFilter } from "../../context/DomainFilterContext";
import { namesByDomain, type NamedObject } from "../../lib/queryNames/names";

export function OutsideDomainsNote({
  names,
  error,
}: {
  names: readonly NamedObject[];
  /** Why the names could not be looked up; null when they were. */
  error: string | null;
}) {
  const { t } = useTranslation();
  const { bringDomains } = useDomainFilter();
  if (error !== null)
    return (
      <Alert color="red" variant="light" py={4} radius={0} data-testid="outside-domains-error">
        {t("queryDomains.lookupFailed", { message: error })}
      </Alert>
    );
  if (names.length === 0) return null;
  return (
    <Group gap="md" px="sm" py={4} data-testid="outside-domains" role="status">
      {[...namesByDomain(names)].map(([domain, texts]) => (
        <Group key={domain} gap="xs" wrap="nowrap" data-testid={`outside-domain-${domain}`}>
          <Text size="xs" c="dimmed">
            {t("queryDomains.outside", { names: texts.join(", "), domain })}
          </Text>
          <Button
            size="compact-xs"
            variant="light"
            style={{ flexShrink: 0 }}
            data-testid={`outside-domain-add-${domain}`}
            onClick={() => bringDomains([domain])}
          >
            {t("queryDomains.add", { domain })}
          </Button>
        </Group>
      ))}
    </Group>
  );
}
