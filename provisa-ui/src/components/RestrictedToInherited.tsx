// Copyright (c) 2026 Kenneth Stott
// Canary: 8c2d5e9a-3b7f-4e01-a6c4-2f9d8b5e1a7c
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2365 (editor amendment): beneath the MultiSelect of explicitly chosen roles, a read-only
// line "Also admits N roles through inheritance" that expands in place to list the inherited roles.
// Absent when the named list admits no additional roles through inheritance.

import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Badge, Group, Text, UnstyledButton } from "@mantine/core";
import { EntityLink } from "./EntityLink";
import { allInheritingRoles, type RoleNode } from "./restrictedToRoles";

export function RestrictedToInherited({
  value,
  roles,
  testId = "restricted-to-inherited",
}: {
  /** The explicitly chosen role IDs in the restriction. */
  value: readonly string[];
  /** The roles tree for inheritance computation. */
  roles: readonly RoleNode[];
  testId?: string;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const inherited = allInheritingRoles(value, roles);
  if (inherited.length === 0) return null;
  return (
    <div data-testid={testId}>
      <UnstyledButton
        onClick={() => setOpen((o) => !o)}
        aria-expanded={open}
        data-testid={`${testId}-toggle`}
      >
        <Text size="xs" c="dimmed" td="underline" style={{ cursor: "pointer" }} data-testid={`${testId}-summary`}>
          {t("restrictedToCell.alsoAdmits", { count: inherited.length })}
        </Text>
      </UnstyledButton>
      {open && (
        <Group gap={4} wrap="wrap" mt={4} data-testid={`${testId}-list`}>
          {inherited.map((role) => (
            <Badge key={role} size="xs" variant="outline" color="gray" ff="monospace">
              {/* REQ-2277 rule 6: each inherited role's name links to its role. */}
              <EntityLink kind="role" id={role}>
                {role}
              </EntityLink>
            </Badge>
          ))}
        </Group>
      )}
    </div>
  );
}
