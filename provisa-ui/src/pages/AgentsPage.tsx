// Copyright (c) 2026 Kenneth Stott
// Canary: b52502ed-5cff-41d1-87ca-6dbea2674c4c
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2465: Agents, a section of its own: the agents a person may use, each with its purpose, its
// domain, its chat and its address for MCP clients. The first is Ask your data, which Provisa ships:
// it answers over everything the person may read, and an organization copies it as the start of an
// agent of its own. Defining one is the Commands page's (REQ-2478); whoever may define an agent has
// the way to its form here, and no one else is shown it.

import { useEffect, useMemo, useState } from "react";
import { Alert, Badge, Button, Code, Group, Paper, SimpleGrid, Text } from "@mantine/core";
import { Bot, Copy, MessageCircle, Pencil } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Link, useNavigate } from "react-router-dom";
import { fetchMcpServer } from "../api/admin";
import { fetchAgentDefinitions, fetchAgents, type AgentOffer } from "../api/agents";
import { EntityLink } from "../components/EntityLink";
import { FilterInput } from "../components/admin/FilterInput";
import { CapabilityGate } from "../components/CapabilityGate";
import { CopyButton } from "../components/CopyButton";
import { CreateButton } from "../components/CreateButton";
import { EmptyState } from "../components/list/EmptyState";
import { PageActions } from "../components/PageActions";
import { PageCommand } from "../components/PageCommand";
import { PageLoading } from "../components/PageLoading";
import { PageTitle } from "../components/PageTitle";
import { useAuth } from "../context/AuthContext";
import { useCapability } from "../hooks/useCapability";
import { matchesQuery } from "../lib/searchItems";
import "./agents/agents.css";
import { NEW_AGENT, copyAgent, editAgent, mcpAddressOf, titled } from "./agents/agentPage";

interface Held {
  agents: AgentOffer[];
  server: { enabled: boolean; url?: string | null };
  /** The agents the person may define. */
  defined: ReadonlySet<string>;
}

/** One agent a person may use. */
function AgentCard({
  title,
  purpose,
  domain,
  to,
  mcpAddress,
  edit,
  copy,
  testId,
}: {
  title: string;
  purpose: string | null;
  domain: string | null;
  /** Its chat page; null for one that has none, or a person who may not chat. */
  to: string | null;
  mcpAddress: string | null;
  edit: ReturnType<typeof editAgent> | null;
  copy: ReturnType<typeof copyAgent> | null;
  testId: string;
}) {
  const { t } = useTranslation();
  return (
    <Paper
      component="article"
      withBorder
      radius="md"
      p="md"
      className="agent-card"
      data-testid={testId}
    >
      <Group justify="space-between" wrap="nowrap" gap="xs">
        <Text component="h2" fw={600} m={0} truncate>
          {title}
        </Text>
        {domain !== null && (
          <Badge variant="light" color="gray" style={{ flexShrink: 0 }}>
            <EntityLink kind="domain" id={domain}>
              {domain}
            </EntityLink>
          </Badge>
        )}
      </Group>
      {purpose !== null && (
        <Text size="sm" className="agent-card__purpose">
          {purpose}
        </Text>
      )}
      {mcpAddress !== null && (
        <Group gap={4} wrap="nowrap">
          <Code className="agent-card__address" title={mcpAddress}>
            {mcpAddress}
          </Code>
          <CopyButton text={mcpAddress} size={14} hint={t("agents.copyAddress")} />
        </Group>
      )}
      <Group gap="xs" mt="auto">
        {to !== null && (
          <Button
            component={Link}
            to={to}
            size="xs"
            leftSection={<MessageCircle size={14} aria-hidden />}
            aria-label={t("agents.openNamed", { name: title })}
            data-testid={`${testId}-open`}
          >
            {t("agents.open")}
          </Button>
        )}
        {edit !== null && (
          <Button
            component={Link}
            to={edit.to}
            state={edit.state}
            size="xs"
            variant="subtle"
            leftSection={<Pencil size={14} aria-hidden />}
            aria-label={t("agents.editNamed", { name: title })}
            data-testid={`${testId}-edit`}
          >
            {t("agents.edit")}
          </Button>
        )}
        {copy !== null && (
          <Button
            component={Link}
            to={copy.to}
            state={copy.state}
            size="xs"
            variant="subtle"
            leftSection={<Copy size={14} aria-hidden />}
            aria-label={t("agents.copyNamed", { name: title })}
            data-testid={`${testId}-copy`}
          >
            {t("agents.copyAsNew")}
          </Button>
        )}
      </Group>
    </Paper>
  );
}

export function AgentsPage() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { actingRoles } = useAuth();
  const mayChat = useCapability("chat");
  const mayDefine = useCapability("agent_rw");
  const [held, setHeld] = useState<Held | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  useEffect(() => {
    let live = true;
    Promise.all([fetchAgents(), fetchMcpServer(), mayDefine ? fetchAgentDefinitions() : []]).then(
      ([agents, server, definitions]) => {
        if (!live) return;
        setError(null);
        setHeld({ agents, server, defined: new Set(definitions.map((d) => d.name)) });
      },
      (e) => live && setError(e instanceof Error ? e.message : String(e)),
    );
    return () => {
      live = false;
    };
  }, [actingRoles, mayDefine]);

  const shown = useMemo(
    () =>
      (held?.agents ?? []).filter((a) => {
        const { title, purpose } = titled(t, a);
        return matchesQuery([a.name, title, a.domainId, purpose], search);
      }),
    [held, search, t],
  );

  return (
    <div className="page" data-testid="agents-page">
      <div className="page-header">
        <PageTitle icon={Bot}>{t("agents.title")}</PageTitle>
        <FilterInput value={search} onChange={setSearch} placeholder={t("agents.filter")} />
        <PageActions>
          <CapabilityGate capability="agent_rw">
            <PageCommand description={t("agents.newHelp")} docs="commands/">
              <CreateButton
                label={t("agents.new")}
                onClick={() => navigate(NEW_AGENT.to, { state: NEW_AGENT.state })}
                data-testid="agents-new"
              />
            </PageCommand>
          </CapabilityGate>
        </PageActions>
      </div>
      {error !== null && (
        <Alert color="red" mb="sm" data-testid="agents-error">
          {error}
        </Alert>
      )}
      {held === null && error === null && <PageLoading />}
      {held !== null && (
        <>
          <SimpleGrid cols={{ base: 1, sm: 2, xl: 3 }} data-testid="agents-list">
            {shown.map((a) => (
              <AgentCard
                key={a.name}
                {...titled(t, a)}
                domain={a.shipped ? null : a.domainId}
                to={mayChat && a.chatPage ? `/agents/${encodeURIComponent(a.name)}` : null}
                mcpAddress={mcpAddressOf(held.server, a.name)}
                edit={held.defined.has(a.name) ? editAgent(a.name) : null}
                copy={a.shipped && mayDefine ? copyAgent(a.name) : null}
                testId={`agent-${a.name}`}
              />
            ))}
          </SimpleGrid>
          {shown.length === 0 && (
            <EmptyState
              testId="agents-none"
              {...(search
                ? {
                    message: t("agents.noneMatch"),
                    action: { label: t("agents.clearFilter"), onClick: () => setSearch("") },
                  }
                : { message: t("agents.none"), readOnlyReason: t("agents.whoDefines") })}
            />
          )}
        </>
      )}
    </div>
  );
}
