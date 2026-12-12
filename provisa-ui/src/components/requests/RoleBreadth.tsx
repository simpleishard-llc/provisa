// Copyright (c) 2026 Kenneth Stott
// Canary: fd89e403-0f60-4037-92c8-a82ae0c04b9d
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2340: how far a role reaches, for the person deciding whether to grant it more: who holds it
// now, and the rules that assign it to people who sign in.

import { useTranslation } from "react-i18next";
import { Stack, Text } from "@mantine/core";
import type { Breadth, BreadthRule } from "../../api/accessRequests";

export function RoleBreadth({ breadth, testId }: { breadth: Breadth; testId: string }) {
  const { t } = useTranslation();
  const rule = (r: BreadthRule) => {
    if (r.kind === "claim")
      return t("accessRequests.ruleClaim", { claim: r.claim, value: r.value });
    return r.kind === "auto_join"
      ? t("accessRequests.ruleAutoJoin", { email: r.email })
      : t("accessRequests.ruleDefault");
  };
  return (
    <Stack gap={0} data-testid={testId}>
      <Text size="xs">
        {t("accessRequests.heldBy", { role: breadth.role_id, count: breadth.count })}
      </Text>
      {breadth.holders.length > 0 && (
        <Text size="xs" c="dimmed" style={{ maxHeight: 96, overflowY: "auto" }}>
          {breadth.holders.join(", ")}
        </Text>
      )}
      {breadth.rules.map((r) => (
        <Text key={JSON.stringify(r)} size="xs" c="dimmed">
          {rule(r)}
        </Text>
      ))}
    </Stack>
  );
}
