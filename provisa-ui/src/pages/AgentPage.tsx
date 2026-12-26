// Copyright (c) 2026 Kenneth Stott
// Canary: 6430d0f8-24c5-41fa-9f16-aa0d11ad342f
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2465: the page of one agent, at its own address, /agents/<name>.

import { useEffect, useState } from "react";
import { Alert } from "@mantine/core";
import { useParams } from "react-router-dom";
import { fetchAgent, fetchAgentDefinitions, type AgentOpened } from "../api/agents";
import { fetchMcpServer } from "../api/admin";
import { fetchMcpChatStatus, type McpChatStatus } from "../api/mcpChat";
import { PageLoading } from "../components/PageLoading";
import { useAuth } from "../context/AuthContext";
import { useCapability } from "../hooks/useCapability";
import type { ChatMsg } from "../hooks/useMcpChat";
import { AgentOpen } from "./agents/AgentOpen";
import { editAgent, keptConversation, mcpAddressOf } from "./agents/agentPage";

export function AgentPage() {
  const name = useParams().name!;
  // Another agent is another page: nothing of one stands on the other's.
  return <OneAgent key={name} name={name} />;
}

interface Held {
  opened: AgentOpened;
  begun: ChatMsg[];
  model: McpChatStatus;
  mcpAddress: string | null;
  mayEdit: boolean;
}

function OneAgent({ name }: { name: string }) {
  const { actingRoles } = useAuth();
  const mayDefine = useCapability("agent_rw");
  const [held, setHeld] = useState<Held | null>(null);
  const [error, setError] = useState<string | null>(null);
  // What the person is offered follows the role they act as; the conversation goes on.
  useEffect(() => {
    let live = true;
    Promise.all([
      fetchAgent(name),
      keptConversation(name),
      fetchMcpChatStatus(),
      fetchMcpServer(),
      mayDefine ? fetchAgentDefinitions() : [],
    ]).then(
      ([opened, begun, model, server, definitions]) => {
        if (!live) return;
        setError(null);
        setHeld({
          opened,
          begun,
          model,
          mcpAddress: mcpAddressOf(server, name),
          mayEdit: definitions.some((d) => d.name === name),
        });
      },
      (e) => {
        if (!live) return;
        setError(e instanceof Error ? e.message : String(e));
        setHeld(null);
      },
    );
    return () => {
      live = false;
    };
  }, [name, actingRoles, mayDefine]);

  return (
    <div className="page agent-page" data-testid="agent-page">
      {error !== null && (
        <Alert color="red" data-testid="agent-refused">
          {error}
        </Alert>
      )}
      {held === null && error === null && <PageLoading />}
      {held !== null && (
        <AgentOpen
          opened={held.opened}
          begun={held.begun}
          onPage={(page) =>
            setHeld((h) => (h === null ? h : { ...h, opened: { ...h.opened, page } }))
          }
          model={held.model}
          mcpAddress={held.mcpAddress}
          editTo={held.mayEdit ? editAgent(name) : null}
        />
      )}
    </div>
  );
}
