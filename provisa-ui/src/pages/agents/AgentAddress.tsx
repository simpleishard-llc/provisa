// Copyright (c) 2026 Kenneth Stott
// Canary: 6d0e41b8-93f7-4c25-a1be-2f58c7d9036a
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2465: the address an MCP client reaches an agent at, with the button that copies it.

import { Code, Group, Text } from "@mantine/core";
import { useTranslation } from "react-i18next";
import { CopyButton } from "../../components/CopyButton";
import "./agents.css";

export function AgentAddress({ address }: { address: string }) {
  const { t } = useTranslation();
  return (
    <Group gap={4} wrap="nowrap" miw={0} maw="100%" data-testid="agent-address">
      <Text size="xs" c="dimmed" className="agent-address__label">
        {t("agents.mcpAddress")}
      </Text>
      <Code className="agent-address__value" title={address}>
        {address}
      </Code>
      <CopyButton text={address} size={14} hint={t("agents.copyAddress")} />
    </Group>
  );
}
