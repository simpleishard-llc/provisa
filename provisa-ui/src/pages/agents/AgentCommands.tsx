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
// parts of the Commands page: its list, the form that creates one, and its panel, read or edited.

import { useState, type FormEvent, type ReactNode } from "react";
import { flushSync } from "react-dom";
import { ActionIcon, Badge, Button, Group, Table, Tabs, Text } from "@mantine/core";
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
import { DetailTabList } from "../../components/detail/DetailTabList";
import { entityName } from "../../components/entityName";
import { FormFooter, FormLayout, FormRead, FormSections } from "../../components/form/FormLayout";
import { useRequiredFields } from "../../components/form/useRequiredFields";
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
import {
  AGENT_SECTIONS,
  asSaved,
  draftOf,
  lacksEssentials,
  type AgentEssential,
  type AgentSection,
} from "./agentDraft";
import { AgentAddress } from "./AgentAddress";
import { AgentFields } from "./AgentFields";
import type { AgentFieldChoices } from "./fieldParts";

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
  // The shipped agent's purpose is said in the reader's language.
  const purposeOf = (a: AgentDefinition) => (a.shipped ? t("nlPage.subtitle") : a.purpose);
  const columns: ListColumn<AgentDefinition>[] = [
    { key: "name", label: t("commandsPage.colName"), sortValue: (a) => a.name },
    {
      key: "domain",
      label: t("commandsPage.colDomain"),
      sortValue: (a) => a.domainId,
      groupValue: (a) => a.domainId,
    },
    { key: "purpose", label: t("agents.purpose"), sortValue: (a) => purposeOf(a) ?? "" },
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
                <Table.Td>{purposeOf(a)}</Table.Td>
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

/** The form of an agent that is not saved yet: every part of it, as its edit form has them, saved
 *  once (REQ-2465: one form defines it, and only its name, domain and roles are required). */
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
  const [section, setSection] = useState<AgentSection>("command");
  return (
    <AgentForm
      start={start}
      taken={taken}
      type={type}
      section={section}
      onSection={setSection}
      choices={choices}
      onSaved={onCreated}
      onCancel={onCancel}
    />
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
  mayChat: boolean;
  onSaved: () => Promise<void>;
  onDuplicate: () => void;
  onDeleted: () => Promise<void>;
}) {
  const { t } = useTranslation();
  const address = agent.mcpAddress ? <AgentAddress address={agent.mcpAddress} /> : null;
  if (editing)
    return (
      <AgentForm
        start={draftOf(agent)}
        address={address}
        section={section}
        onSection={onSection}
        choices={choices}
        onSaved={async () => {
          await onSaved();
          onEditing(false);
        }}
        onCancel={() => onEditing(false)}
      />
    );
  return (
    <PanelBody data-testid="agent-read">
      <SectionTabs value={section} onChange={onSection} />
      {agent.shipped && (
        <Text size="sm" c="dimmed" data-testid="agent-shipped">
          {t("agents.shippedNote")}
        </Text>
      )}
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
          {address}
        </Group>
      )}
      <FormRead>
        <FormSections active={section} fallback="command" onSections={noSections}>
          <AgentFields agent={agent} onChange={noSections} choices={choices} named />
        </FormSections>
      </FormRead>
      {section === "command" && agent.known !== undefined && (
        <DetailFields testId="agent-known" fields={knownFields(t, agent.known)} />
      )}
      <PanelActions>
        <Group gap="sm" wrap="nowrap">
          {!agent.shipped && (
            <ActionIcon
              aria-label={t("commandsPage.editAria", { name: agent.name })}
              onClick={() => onEditing(true)}
              data-testid="agent-edit"
            >
              <Pencil size={14} />
            </ActionIcon>
          )}
          <PanelDuplicate
            name={agent.name}
            onDuplicate={onDuplicate}
            testId="command-duplicate-agent"
          />
          {!agent.shipped && (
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
          )}
        </Group>
      </PanelActions>
    </PanelBody>
  );
}

/** The one form of an agent, new or saved before. */
function AgentForm({
  start,
  taken,
  type,
  address,
  section,
  onSection,
  choices,
  onSaved,
  onCancel,
}: {
  start: AgentDefinition;
  /** Of a new agent: the names it cannot have. Without them the agent exists and keeps its name. */
  taken?: ReadonlySet<string>;
  type?: ReactNode;
  /** Its MCP address, to copy; null where the MCP server is off. A new agent has none yet. */
  address?: ReactNode;
  section: AgentSection;
  onSection: (section: AgentSection) => void;
  choices: AgentFieldChoices;
  onSaved: (name: string) => Promise<void>;
  onCancel: () => void;
}) {
  const { t } = useTranslation();
  const [draft, setDraft] = useState(start);
  const [saving, setSaving] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const named = taken === undefined;
  const essentials = useRequiredFields<AgentEssential>({
    ...(named ? {} : { name: draft.name }),
    domain: draft.domainId,
    roles: draft.roles,
  });
  const save = async (e: FormEvent) => {
    e.preventDefault();
    setProblem(null);
    // The required fields are on the first tab, and a tab out of view is not drawn: a save from
    // another one shows them before it marks what is missing.
    if (lacksEssentials(draft)) {
      flushSync(() => onSection("command"));
      essentials.validate();
      return;
    }
    // A save under the name of one that exists would change that one.
    if (taken?.has(draft.name)) {
      onSection("command");
      setProblem(t("agents.nameTaken", { name: draft.name }));
      return;
    }
    setSaving(true);
    try {
      await saveAgentDefinition(asSaved(draft));
      notifySuccess(t("agents.saved", { name: draft.name }));
      await onSaved(draft.name);
    } catch (err) {
      setProblem(why(err));
    } finally {
      setSaving(false);
    }
  };
  return (
    <form id="agent-form" onSubmit={save} data-testid="agent-form">
      <PanelBody>
        <SectionTabs value={section} onChange={onSection} />
        {section === "command" && address}
        <FormLayout>
          <FormSections active={section} fallback="command" onSections={noSections}>
            {type}
            <AgentFields
              agent={draft}
              onChange={(change) => setDraft((was) => ({ ...was, ...change }))}
              choices={choices}
              named={named}
              essentials={essentials}
            />
          </FormSections>
        </FormLayout>
        <FormFooter
          panel
          submit
          form="agent-form"
          saving={saving}
          problem={problem}
          onCancel={onCancel}
          saveProps={{ "data-testid": "agent-save" }}
        />
      </PanelBody>
    </form>
  );
}
