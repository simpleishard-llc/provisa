// Copyright (c) 2026 Kenneth Stott
// Canary: 7a69db07-8cd9-4358-bed1-5ad782484ab9
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The tools a reply called, a badge each: running, done or failed, with what it was given in its tip.

import { Badge, Group, Loader, Stack, Text } from "@mantine/core";
import { Check, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import { TipSurface } from "./Tip";
import { WRAP } from "./chatWrap";
import type { ToolEvent } from "../hooks/useMcpChat";

export function ChatTools({
  tools,
  live,
}: {
  tools: ToolEvent[];
  /** Its reply is being made. Of one that was stopped, no call is still running. */
  live: boolean;
}) {
  const { t } = useTranslation();
  const running = (tool: ToolEvent) => live && tool.running === true;
  return (
    <Stack gap={4}>
      <Group gap={6} wrap="wrap">
        {tools.map((tl, i) => (
          <TipSurface
            key={i}
            content={
              <Text
                component="pre"
                size="xs"
                style={{ margin: 0, whiteSpace: "pre-wrap", maxWidth: 280 }}
              >
                {tl.input !== undefined ? JSON.stringify(tl.input, null, 2) : "(no params)"}
              </Text>
            }
          >
            <Badge
              size="sm"
              variant={running(tl) ? "outline" : "light"}
              color={tl.error ? "red" : running(tl) ? "grape" : "teal"}
              data-testid="chat-panel-tool-badge"
              data-running={running(tl) ? "true" : "false"}
              leftSection={
                running(tl) ? (
                  <Loader size={10} color="grape" data-testid="chat-panel-tool-spinner" />
                ) : tl.error ? (
                  <X size={10} data-testid="chat-panel-tool-error-icon" />
                ) : (
                  <Check size={10} data-testid="chat-panel-tool-done-icon" />
                )
              }
            >
              {tl.name}
            </Badge>
          </TipSurface>
        ))}
      </Group>
      {/* REQ-2114: why the server refused a change, in view: a mark alone does not say. */}
      {tools.map(
        (tool) =>
          tool.refused !== undefined && (
            <Text key={tool.id} size="xs" c="red" data-testid="chat-tool-refused" style={WRAP}>
              {t("chatPanel.refused", { reason: tool.refused })}
            </Text>
          ),
      )}
    </Stack>
  );
}
