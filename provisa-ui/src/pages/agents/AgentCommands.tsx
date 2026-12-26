// Copyright (c) 2026 Kenneth Stott
// Canary: aefbd3e4-eb2b-49ab-b84f-81c10046f7f0
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2478: an agent is the third type of command beside a function and a webhook. These are its
// parts of the Commands page: its list, the short step that creates one, and its panel, read or
// edited.

import { useState, type FormEvent, type ReactNode } from "react";
import { ActionIcon, Badge, Button, Card, Code, Group, Stack, Table, Tabs } from "@mantine/core";
import { MessageCircle, Pencil } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { DetailFields } from "../../components/detail/DetailFields";
import { knownFields } from "../commands/hints";
import {
  deleteAgentDefinition,
  hasPage,
  saveAgentDefinition,
  type AgentDefinition,
} from "../../api/agents";
import { CopyButton } from "../../components/CopyButton";
import { DetailTabList } from "../../components/detail/DetailTabList";
import { entityName } from "../../components/entityName";
import { FormFooter, FormLayout, FormRead, FormSections } from "../../components/form/FormLayout";
import {
  ListHead,
  ListItems,
  ListPager,
  ListRow,
  ListTable,
} from "../../components/list/ListTable";
import { EmptyState } from "../../components/list/EmptyState";
import { PanelBody, PanelStrip } from "../../components/list/PanelBody";
import { PanelDelete } from "../../components/list/PanelDelete";
import { PanelDuplicate } from "../../components/list/PanelDuplicate";
import { PanelActions } from "../../components/list/SplitPane";
import { useListSortGroup, type ListColumn } from "../../components/list/useListSortGroup";
import { RestrictedToCell } from "../../components/RestrictedToCell";
import { notifySuccess } from "../../lib/notifySuccess";
import type { Role } from "../../types/auth";
import { AGENT_SECTIONS, asSaved, draftOf, type AgentSection } from "./agentDraft";
import { AgentEssentials, AgentFields, type AgentFieldChoices } from "./AgentFields";

/** The agents, each opened in the panel by a click on its row. */
export function AgentCommandList({
  agents,
  held,
  roles,
  selected,
  onSelect,
  onCreate,
}: {
  /** Those the page's filters show, of the number it holds. */
  agents: AgentDefinition[];
  held: number;
  roles: Role[];
  selected: string | null;
  onSelect: (name: string) => void;
  onCreate: () => void;
}) {
  const { t } = useTranslation();
  const chat = (a: AgentDefinition) =>
    hasPage(a) ? t("agents.hasChatPage") : t("agents.headless");
  const columns: ListColumn<AgentDefinition>[] = [
    { key: "name", label: t("commandsPage.colName"), sortValue: (a) => a.name },
    {
      key: "domain",
      label: t("commandsPage.colDomain"),
      sortValue: (a) => a.domainId,
      groupValue: (a) => a.domainId,
    },
    { key: "purpose", label: t("agents.purpose"), sortValue: (a) => a.purpose ?? "" },
    { key: "chat", label: t("agents.chatPage"), sortValue: chat, groupValue: chat },
    {
      key: "visibleTo",
      label: t("commandsPage.colVisibleTo"),
      sortValue: (a) => a.roles.join(", ") || t("restrictedToCell.noRole"),
    },
  ];
  const state = useListSortGroup(agents, columns, "commands-agents");
  if (held === 0)
    return (
      <EmptyState
        message={t("agents.noneDefined")}
        action={{ label: t("agents.new"), onClick: onCreate }}
        testId="commands-agents-empty"
      />
    );
  return (
    <>
      <ListTable minWidth={720} testId="commands-agents-list">
        <ListHead
          sortGroup={state}
          columns={[
            { col: "name" },
            { col: "domain" },
            { col: "purpose", hide: 1 },
            { col: "chat", hide: 2 },
            { col: "visibleTo", hide: 3 },
          ]}
        />
        <Table.Tbody>
          <ListItems
            state={state}
            colSpan={5}
            rowKey={(a) => `agent:${a.name}`}
            render={(a) => (
              <ListRow
                key={a.name}
                testId={`commands-agent-row-${a.name}`}
                selected={selected === a.name}
                onClick={() => onSelect(a.name)}
              >
                <Table.Td>{a.name}</Table.Td>
                <Table.Td>{entityName("domain", a.domainId)}</Table.Td>
                <Table.Td>{a.purpose}</Table.Td>
                <Table.Td>
                  <Badge size="sm" variant="light" color={hasPage(a) ? "green" : "gray"}>
                    {chat(a)}
                  </Badge>
                </Table.Td>
                <Table.Td>
                  <RestrictedToCell
                    entries={a.roles}
                    roles={roles}
                    testId={`commands-agent-restricted-${a.name}`}
                  />
                </Table.Td>
              </ListRow>
            )}
          />
        </Table.Tbody>
      </ListTable>
      <ListPager state={state} />
    </>
  );
}

const why = (e: unknown) => (e instanceof Error ? e.message : String(e));

/** The short step that creates an agent: only what it needs in order to exist. The rest is set in
 *  the edit form it opens in. */
export function AgentCreate({
  start,
  taken,
  type,
  choices,
  onCreated,
  onCancel,
}: {
  /** What it starts as: empty, or the definition of the agent it is a copy of. */
  start: AgentDefinition;
  taken: ReadonlySet<string>;
  /** The command type picker, which this form shares with the other types. */
  type: ReactNode;
  choices: AgentFieldChoices;
  onCreated: (name: string) => Promise<void>;
  onCancel: () => void;
}) {
  const { t } = useTranslation();
  const [agent, setAgent] = useState(start);
  const [saving, setSaving] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const save = async (e: FormEvent) => {
    e.preventDefault();
    // A save under the name of one that exists would change that one.
    if (taken.has(agent.name)) {
      setProblem(t("agents.nameTaken", { name: agent.name }));
      return;
    }
    setSaving(true);
    setProblem(null);
    try {
      await saveAgentDefinition(asSaved(agent));
      notifySuccess(t("agents.saved", { name: agent.name }));
      await onCreated(agent.name);
    } catch (err) {
      setProblem(why(err));
    } finally {
      setSaving(false);
    }
  };
  return (
    <Card component="form" id="agent-create-form" withBorder onSubmit={save}>
      <Stack gap="sm">
        <FormLayout>
          {type}
          <AgentEssentials
            agent={agent}
            onChange={(change) => setAgent((was) => ({ ...was, ...change }))}
            choices={choices}
          />
        </FormLayout>
        <FormFooter
          panel
          submit
          form="agent-create-form"
          saving={saving}
          problem={problem}
          onCancel={onCancel}
          saveProps={{ "data-testid": "agent-save" }}
        />
      </Stack>
    </Card>
  );
}

function SectionTabs({
  value,
  onChange,
}: {
  value: AgentSection;
  onChange: (section: AgentSection) => void;
}) {
  const { t } = useTranslation();
  return (
    <PanelStrip>
      <Tabs value={value} onChange={(v) => v && onChange(v as AgentSection)}>
        <DetailTabList aria-label={t("agents.sections")}>
          {AGENT_SECTIONS.map((section) => (
            <Tabs.Tab key={section} value={section} data-testid={`agent-section-${section}`}>
              {t(`agents.section_${section}`)}
            </Tabs.Tab>
          ))}
        </DetailTabList>
      </Tabs>
    </PanelStrip>
  );
}

const noSections = () => {};

/** One agent in the panel: read, or edited in the same form. */
export function AgentPanel({
  agent,
  editing,
  onEditing,
  section,
  onSection,
  choices,
  mcpAddress,
  mayChat,
  onSaved,
  onDuplicate,
  onDeleted,
}: {
  agent: AgentDefinition;
  editing: boolean;
  onEditing: (editing: boolean) => void;
  section: AgentSection;
  onSection: (section: AgentSection) => void;
  choices: AgentFieldChoices;
  mcpAddress: string | null;
  mayChat: boolean;
  onSaved: () => Promise<void>;
  onDuplicate: () => void;
  onDeleted: () => Promise<void>;
}) {
  const { t } = useTranslation();
  const tabs = <SectionTabs value={section} onChange={onSection} />;
  if (editing)
    return (
      <AgentEdit
        agent={agent}
        tabs={tabs}
        section={section}
        choices={choices}
        onDone={() => onEditing(false)}
        onSaved={onSaved}
      />
    );
  return (
    <PanelBody data-testid="agent-read">
      {tabs}
      {section === "command" && (
        <Group gap="xs">
          {hasPage(agent) && mayChat && (
            <Button
              component={Link}
              to={`/agents/${encodeURIComponent(agent.name)}`}
              size="xs"
              variant="light"
              leftSection={<MessageCircle size={14} aria-hidden />}
              data-testid="agent-open-chat"
            >
              {t("agents.open")}
            </Button>
          )}
          {mcpAddress !== null && (
            <Group gap={4} wrap="nowrap" miw={0}>
              <Code className="agent-card__address" title={mcpAddress}>
                {mcpAddress}
              </Code>
              <CopyButton text={mcpAddress} size={14} hint={t("agents.copyAddress")} />
            </Group>
          )}
        </Group>
      )}
      <FormRead>
        <FormSections active={section} fallback="command" onSections={noSections}>
          <AgentFields agent={agent} onChange={noSections} choices={choices} />
        </FormSections>
      </FormRead>
      {section === "command" && agent.known !== undefined && (
        <DetailFields testId="agent-known" fields={knownFields(t, agent.known)} />
      )}
      <PanelActions>
        <Group gap="sm" wrap="nowrap">
          <ActionIcon
            aria-label={t("commandsPage.editAria", { name: agent.name })}
            onClick={() => onEditing(true)}
            data-testid="agent-edit"
          >
            <Pencil size={14} />
          </ActionIcon>
          <PanelDuplicate
            name={agent.name}
            onDuplicate={onDuplicate}
            testId="command-duplicate-agent"
          />
          <PanelDelete
            itemKey={`agent:${agent.name}`}
            title={t("agents.deleteTitle", { name: agent.name })}
            consequence={t("agents.deleteConsequence")}
            ariaLabel={t("agents.deleteAria", { name: agent.name })}
            testId={`command-delete-agent-${agent.name}`}
            onDelete={async () => {
              await deleteAgentDefinition(agent.name);
              await onDeleted();
            }}
          />
        </Group>
      </PanelActions>
    </PanelBody>
  );
}

function AgentEdit({
  agent,
  tabs,
  section,
  choices,
  onDone,
  onSaved,
}: {
  agent: AgentDefinition;
  tabs: ReactNode;
  section: AgentSection;
  choices: AgentFieldChoices;
  onDone: () => void;
  onSaved: () => Promise<void>;
}) {
  const { t } = useTranslation();
  const [draft, setDraft] = useState(() => draftOf(agent));
  const [saving, setSaving] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const save = async (e: FormEvent) => {
    e.preventDefault();
    setSaving(true);
    setProblem(null);
    try {
      await saveAgentDefinition(asSaved(draft));
      notifySuccess(t("agents.saved", { name: draft.name }));
      await onSaved();
      onDone();
    } catch (err) {
      setProblem(why(err));
    } finally {
      setSaving(false);
    }
  };
  return (
    <form id="agent-form" onSubmit={save} data-testid="agent-form">
      <PanelBody>
        {tabs}
        <FormLayout>
          <FormSections active={section} fallback="command" onSections={noSections}>
            <AgentFields
              agent={draft}
              onChange={(change) => setDraft((was) => ({ ...was, ...change }))}
              choices={choices}
            />
          </FormSections>
        </FormLayout>
        <FormFooter
          panel
          submit
          form="agent-form"
          saving={saving}
          problem={problem}
          onCancel={onDone}
          saveProps={{ "data-testid": "agent-save" }}
        />
      </PanelBody>
    </form>
  );
}
