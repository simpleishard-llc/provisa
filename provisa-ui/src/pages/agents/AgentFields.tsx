// Copyright (c) 2026 Kenneth Stott
// Canary: 7df28ff7-3b7d-4b95-95d8-a03582c7afed
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2465: the one form that defines an agent, in sections. Read (inside FormRead) it lists the
// same fields. The layout is edited beside a live view of the page it makes.

import { useState } from "react";
import { Alert, Checkbox, NumberInput, Switch, Text, TextInput, Textarea } from "@mantine/core";
import { useTranslation } from "react-i18next";
import {
  type AgentAskValue,
  type AgentContract,
  type AgentSetting,
  type AgentSkill,
  type AgentValue,
  type AgentValueType,
} from "../../api/agents";
import {
  FieldGroup,
  FormChecks,
  FormEntry,
  FormField,
  FormIdentifiers,
  FormSection,
} from "../../components/form/FormLayout";
import { useFormRead } from "../../components/form/formRead";
import type { RequiredFields } from "../../components/form/useRequiredFields";
import { MultiSelect } from "../../components/MultiSelect";
import { Select } from "../../components/Select";
import { assignableDomainIds } from "../../lib/internalDomains";
import { CommandHintFields } from "../commands/CommandHints";
import { ImageSourceFields } from "./ImageSourceFields";
import { RolesField } from "./RolesField";
import { StepsFields } from "./StepsFields";
import {
  type AgentEssential,
  RESULT_TYPES,
  VALUE_TYPES,
  imageOf,
  lackedByRoles,
  retyped,
  startValue,
  withChosen,
} from "./agentDraft";
import { Add, type FieldsProps, ListHeading, Remove } from "./fieldParts";
import { PageFields } from "./PageFields";

const same = (id: string) => ({ id, label: id });

interface EssentialsProps extends FieldsProps {
  /** It exists: its name is its address, and stays. */
  named: boolean;
  /** The check of the fields it must have; none where the form is read. */
  essentials?: RequiredFields<AgentEssential>;
}

/** What an agent must have to exist: its name, domain and roles. */
function AgentEssentials({ agent, onChange, choices, named, essentials }: EssentialsProps) {
  const { t } = useTranslation();
  return (
    <>
      {!named && (
        <FormIdentifiers>
          <FormField size="medium" hint={t("agents.nameHint")}>
            <TextInput
              label={t("agents.name")}
              required
              {...essentials?.field("name")}
              value={agent.name}
              onChange={(e) => onChange({ name: e.currentTarget.value })}
              data-testid="agent-name"
            />
          </FormField>
        </FormIdentifiers>
      )}
      <FormField
        size="medium"
        help={t("agents.domainHelp")}
        docs="define-an-agent/#name-domain-and-roles"
      >
        <Select
          label={t("agents.domain")}
          required
          {...essentials?.field("domain")}
          data={assignableDomainIds(choices.domains)}
          value={agent.domainId || null}
          allowDeselect={false}
          onChange={(v) => onChange({ domainId: v ?? agent.domainId })}
          data-testid="agent-domain"
        />
      </FormField>
      <RolesField
        value={agent.roles}
        onChange={(roles) => onChange({ roles })}
        choices={choices.roles}
        roles={choices.roleNodes}
        field={essentials?.field("roles")}
      />
    </>
  );
}

function DefinitionFields(props: EssentialsProps) {
  const { t } = useTranslation();
  const { agent, onChange, choices } = props;
  return (
    <>
      <AgentEssentials {...props} />
      <FormField
        size="long"
        help={t("agents.purposeHelp")}
        docs="define-an-agent/#purpose-and-opening"
      >
        <TextInput
          label={t("agents.purpose")}
          value={agent.purpose ?? ""}
          onChange={(e) => onChange({ purpose: e.currentTarget.value })}
          data-testid="agent-purpose"
        />
      </FormField>
      <FormField
        size="medium"
        help={t("agents.otherDomainsHelp")}
        docs="define-an-agent/#other-domains-and-commands"
      >
        <MultiSelect
          label={t("agents.otherDomains")}
          placeholder="" // none chosen is none, not all
          options={withChosen(
            choices.domains.filter((d) => d !== agent.domainId),
            agent.otherDomains,
          )}
          value={agent.otherDomains}
          onChange={(otherDomains) => onChange({ otherDomains })}
        />
      </FormField>
      <FormField
        size="medium"
        hint={t("agents.commandsHint")}
        help={t("agents.commandsHelp")}
        docs="define-an-agent/#other-domains-and-commands"
      >
        <MultiSelect
          label={t("agents.commands")}
          placeholder=""
          options={withChosen(
            choices.commands.filter((c) => c !== agent.name),
            agent.commands,
          )}
          value={agent.commands}
          onChange={(commands) => onChange({ commands })}
        />
      </FormField>
      {lackedByRoles(agent, choices.agents, choices.roleNodes).map((lacks) => (
        <FormField size="full" key={lacks.role}>
          <Alert color="yellow" data-testid={`agent-role-lacks-${lacks.role}`}>
            {t("agents.roleLacks", { role: lacks.role, agents: lacks.agents.join(", ") })}
          </Alert>
        </FormField>
      ))}
      <FormChecks>
        <FormField
          size="short"
          help={t("agents.chatPageHelp")}
          docs="define-an-agent/#purpose-and-opening"
        >
          <Switch
            label={t("agents.chatPage")}
            checked={agent.chatPage}
            onChange={(e) => onChange({ chatPage: e.currentTarget.checked })}
            data-testid="agent-chat-page"
          />
        </FormField>
      </FormChecks>
      <CommandHintFields agent hints={agent.hints} onChange={(hints) => onChange({ hints })} />
      <FormField
        size="full"
        help={t("agents.openingMessageHelp")}
        docs="define-an-agent/#purpose-and-opening"
      >
        <Textarea
          label={t("agents.openingMessage")}
          autosize
          minRows={2}
          value={agent.openingMessage ?? ""}
          onChange={(e) => onChange({ openingMessage: e.currentTarget.value })}
          data-testid="agent-opening-message"
        />
      </FormField>
      <FormField
        size="full"
        hint={t("agents.onePerLine")}
        help={t("agents.suggestedQuestionsHelp")}
        docs="define-an-agent/#purpose-and-opening"
      >
        <Textarea
          label={t("agents.suggestedQuestions")}
          autosize
          minRows={2}
          value={agent.suggestedQuestions.join("\n")}
          onChange={(e) => onChange({ suggestedQuestions: e.currentTarget.value.split("\n") })}
          data-testid="agent-suggested-questions"
        />
      </FormField>
      <FormField size="long" help={t("agents.sitesHelp")} docs="embedded-agents/">
        <Textarea
          label={t("agents.sites")}
          autosize
          minRows={2}
          value={agent.sites.join("\n")}
          onChange={(e) => onChange({ sites: e.currentTarget.value.split("\n") })}
          data-testid="agent-sites"
        />
      </FormField>
    </>
  );
}

const FIRST_FILE = "SKILL.md";

function InstructionFields({ agent, onChange }: FieldsProps) {
  const { t } = useTranslation();
  const setSkill = (at: number, skill: AgentSkill) =>
    onChange({ skills: agent.skills.map((s, i) => (i === at ? skill : s)) });
  return (
    <>
      <FormField
        size="full"
        hint={t("agents.instructionsHint")}
        help={t("agents.instructionsHelp")}
        docs="define-an-agent/#instructions-and-skills"
      >
        <Textarea
          label={t("agents.instructions")}
          autosize
          minRows={8}
          value={agent.instructions ?? ""}
          onChange={(e) => onChange({ instructions: e.currentTarget.value })}
          data-testid="agent-instructions"
        />
      </FormField>
      <FormField
        size="full"
        hint={t("agents.updateWhenHint")}
        help={t("agents.updateWhenHelp")}
        docs="define-an-agent/#results"
      >
        <Textarea
          label={t("agents.updateWhen")}
          autosize
          minRows={2}
          value={agent.updateWhen ?? ""}
          onChange={(e) => onChange({ updateWhen: e.currentTarget.value })}
          data-testid="agent-update-when"
        />
      </FormField>
      <ListHeading
        count={agent.skills.length}
        help={t("agents.skillsHelp")}
        docs="define-an-agent/#instructions-and-skills"
      >
        {t("agents.skills")}
      </ListHeading>
      {agent.skills.map((skill, i) => {
        const files = Object.entries(skill.files);
        const setFiles = (next: [string, string][]) =>
          setSkill(i, { ...skill, files: Object.fromEntries(next) });
        return (
          <FormEntry key={i} data-testid={`agent-skill-${i}`}>
            <FieldGroup row>
              <FormField size="medium" hint={t("agents.skillNameHint")}>
                <TextInput
                  label={t("agents.skillName")}
                  required
                  value={skill.name}
                  onChange={(e) => setSkill(i, { ...skill, name: e.currentTarget.value })}
                />
              </FormField>
              <Remove
                what={skill.name || String(i + 1)}
                onRemove={() => onChange({ skills: agent.skills.filter((_, at) => at !== i) })}
              />
            </FieldGroup>
            {files.map(([path, text], f) => (
              <SkillFile
                key={f}
                path={path}
                text={text}
                taken={files.map(([p]) => p).filter((p) => p !== path)}
                onChange={(next) => setFiles(files.map((file, at) => (at === f ? next : file)))}
                onRemove={() => setFiles(files.filter((_, at) => at !== f))}
              />
            ))}
            <Add
              label={t("agents.addFile")}
              testId={`agent-add-file-${i}`}
              onAdd={() => {
                let n = files.length + 1;
                while (`file-${n}.md` in skill.files) n += 1;
                setFiles([...files, [`file-${n}.md`, ""]]);
              }}
            />
          </FormEntry>
        );
      })}
      <Add
        label={t("agents.addSkill")}
        testId="agent-add-skill"
        onAdd={() =>
          onChange({ skills: [...agent.skills, { name: "", files: { [FIRST_FILE]: "" } }] })
        }
      />
    </>
  );
}

/** One file of a skill. Every skill has its SKILL.md, whose name stays. */
function SkillFile({
  path,
  text,
  taken,
  onChange,
  onRemove,
}: {
  path: string;
  text: string;
  taken: string[];
  onChange: (file: [string, string]) => void;
  onRemove: () => void;
}) {
  const { t } = useTranslation();
  const read = useFormRead();
  // A path is a key of the folder: one that another file has is not taken over, only marked.
  const [typed, setTyped] = useState(path);
  const refused = typed !== path;
  return (
    <>
      {path !== FIRST_FILE && !read && (
        <FieldGroup row>
          <FormField size="medium">
            <TextInput
              label={t("agents.filePath")}
              value={typed}
              error={refused ? t("agents.filePathTaken") : undefined}
              onChange={(e) => {
                const next = e.currentTarget.value;
                setTyped(next);
                if (next.trim() !== "" && !taken.includes(next)) onChange([next, text]);
              }}
            />
          </FormField>
          <Remove what={path} onRemove={onRemove} />
        </FieldGroup>
      )}
      <FormField size="full">
        <Textarea
          label={path}
          autosize
          minRows={4}
          value={text}
          onChange={(e) => onChange([path, e.currentTarget.value])}
        />
      </FormField>
    </>
  );
}

type Typed = AgentAskValue | AgentSetting;

/** The name, type, options and default of one typed value. */
function TypedFields<T extends Typed>({
  value,
  onChange,
  needsDefault,
  at,
  onRemove,
}: {
  value: T;
  onChange: (value: T) => void;
  needsDefault: boolean;
  /** Its place in its list, which names it until it has a name. */
  at: number;
  onRemove: () => void;
}) {
  const { t } = useTranslation();
  const chosen = value.type === "choice" || value.type === "choices";
  const setDefault = (next: AgentValue) => onChange({ ...value, default: next });
  return (
    <>
      <FormField size="medium">
        <TextInput
          label={t("agents.name")}
          required
          value={value.name}
          onChange={(e) => onChange({ ...value, name: e.currentTarget.value })}
        />
      </FormField>
      <FormField size="short">
        <Select
          label={t("agents.type")}
          data={VALUE_TYPES.map((type) => ({ value: type, label: t(`agents.type_${type}`) }))}
          value={value.type}
          allowDeselect={false}
          onChange={(type) => onChange(retyped(value, type as AgentValueType, needsDefault))}
        />
      </FormField>
      {chosen && (
        <FormField size="long" hint={t("agents.onePerLine")}>
          <Textarea
            label={t("agents.options")}
            required
            autosize
            value={value.options.join("\n")}
            onChange={(e) => onChange({ ...value, options: e.currentTarget.value.split("\n") })}
          />
        </FormField>
      )}
      {value.type !== "domains" && <DefaultInput value={value} onChange={setDefault} />}
      <Remove what={value.name || String(at + 1)} onRemove={onRemove} />
    </>
  );
}

/** What a value is until it is given another. */
function DefaultInput({ value, onChange }: { value: Typed; onChange: (v: AgentValue) => void }) {
  const { t } = useTranslation();
  const label = t("agents.default");
  const options = value.options.filter((o) => o.trim() !== "");
  if (value.type === "boolean")
    return (
      <FormField size="short" afterLabel>
        <Switch
          label={label}
          checked={value.default === true}
          onChange={(e) => onChange(e.currentTarget.checked)}
        />
      </FormField>
    );
  if (value.type === "number")
    return (
      <FormField size="medium">
        <NumberInput
          label={label}
          value={(value.default ?? "") as number | string}
          onChange={(v) => onChange(v === "" ? null : Number(v))}
        />
      </FormField>
    );
  if (value.type === "choice")
    return (
      <FormField size="medium">
        <Select
          label={label}
          // REQ-603: what an answer may use is chosen by its name, not by the value kept.
          data={
            value.name === "strict"
              ? options.map((o) => ({ value: o, label: t(`queryChoice.${o}`) }))
              : options
          }
          value={value.default as string | null}
          onChange={onChange}
        />
      </FormField>
    );
  if (value.type === "choices")
    return (
      <FormField size="medium">
        <MultiSelect
          label={label}
          options={options.map(same)}
          value={(value.default ?? []) as string[]}
          onChange={onChange}
        />
      </FormField>
    );
  return (
    <FormField size="medium">
      <TextInput
        label={label}
        type={value.type === "date" ? "date" : "text"}
        value={(value.default ?? "") as string}
        onChange={(e) => onChange(e.currentTarget.value || (value.type === "date" ? null : ""))}
      />
    </FormField>
  );
}

function ContractFields({ agent, onChange }: FieldsProps) {
  const { t } = useTranslation();
  const contract: AgentContract = agent.contract ?? { ask: [], results: [] };
  const put = (change: Partial<AgentContract>) =>
    onChange({ contract: { ...contract, ...change } });
  const at = <T,>(items: T[], i: number, item: T) => items.map((was, n) => (n === i ? item : was));
  const without = <T,>(items: T[], i: number) => items.filter((_, n) => n !== i);
  return (
    <>
      <ListHeading
        count={contract.results.length}
        help={t("agents.resultsHelp")}
        docs="define-an-agent/#results"
      >
        {t("agents.results")}
      </ListHeading>
      <FormField size="full">
        <Text size="sm" c="dimmed">
          {t("agents.resultsHint")}
        </Text>
      </FormField>
      {contract.results.map((r, i) => (
        <FieldGroup row key={i} data-testid={`agent-declared-result-${i}`}>
          <FormField size="medium">
            <TextInput
              label={t("agents.name")}
              required
              value={r.name}
              onChange={(e) =>
                put({ results: at(contract.results, i, { ...r, name: e.currentTarget.value }) })
              }
            />
          </FormField>
          <FormField size="short">
            <Select
              label={t("agents.type")}
              data={RESULT_TYPES.map((type) => ({ value: type, label: t(`agents.type_${type}`) }))}
              value={r.type}
              allowDeselect={false}
              onChange={(type) =>
                put({
                  results: at(contract.results, i, {
                    ...r,
                    type: type as (typeof RESULT_TYPES)[number],
                    source: type === "image" ? imageOf("chart", contract) : null,
                  }),
                })
              }
            />
          </FormField>
          <Remove
            what={r.name || String(i + 1)}
            onRemove={() => put({ results: without(contract.results, i) })}
          />
          <FormField
            size="long"
            help={t("agents.resultDescriptionHelp")}
            docs="define-an-agent/#results"
          >
            <TextInput
              label={t("agents.resultDescription")}
              value={r.description}
              onChange={(e) =>
                put({
                  results: at(contract.results, i, { ...r, description: e.currentTarget.value }),
                })
              }
            />
          </FormField>
          {r.source && (
            <ImageSourceFields
              source={r.source}
              contract={contract}
              commands={agent.commands}
              onChange={(source) => put({ results: at(contract.results, i, { ...r, source }) })}
            />
          )}
        </FieldGroup>
      ))}
      <Add
        label={t("agents.addResult")}
        testId="agent-add-result"
        onAdd={() =>
          put({ results: [...contract.results, { name: "", type: "text", description: "" }] })
        }
      />

      <ListHeading
        count={contract.ask.length}
        help={t("agents.askValuesHelp")}
        docs="define-an-agent/#values-asked-with-the-question"
      >
        {t("agents.askValues")}
      </ListHeading>
      {contract.ask.map((v, i) => (
        <FieldGroup row key={i} data-testid={`agent-ask-value-${i}`}>
          <TypedFields
            value={v}
            needsDefault={false}
            at={i}
            onRemove={() => put({ ask: without(contract.ask, i) })}
            onChange={(next) => put({ ask: at(contract.ask, i, next) })}
          />
          <FormChecks>
            <FormField size="short">
              <Checkbox
                label={t("agents.required")}
                checked={v.required}
                onChange={(e) =>
                  put({ ask: at(contract.ask, i, { ...v, required: e.currentTarget.checked }) })
                }
              />
            </FormField>
          </FormChecks>
        </FieldGroup>
      ))}
      <Add
        label={t("agents.addAskValue")}
        testId="agent-add-ask-value"
        onAdd={() =>
          put({
            ask: [
              ...contract.ask,
              { name: "", type: "text", default: null, options: [], required: false },
            ],
          })
        }
      />

      <ListHeading
        count={agent.settings.length}
        help={t("agents.settingsHelp")}
        docs="define-an-agent/#settings"
      >
        {t("agents.settings")}
      </ListHeading>
      {agent.settings.map((s, i) => (
        <FieldGroup row key={i} data-testid={`agent-setting-${i}`}>
          <TypedFields
            value={s}
            needsDefault
            at={i}
            onRemove={() => onChange({ settings: without(agent.settings, i) })}
            onChange={(next) => onChange({ settings: at(agent.settings, i, next) })}
          />
          <FormField size="medium" help={t("agents.setterHelp")} docs="define-an-agent/#settings">
            <Select
              label={t("agents.setter")}
              data={[
                { value: "definer", label: t("agents.setter_definer") },
                { value: "person", label: t("agents.setter_person") },
              ]}
              value={s.setter}
              allowDeselect={false}
              onChange={(setter) =>
                onChange({
                  settings: at(agent.settings, i, {
                    ...s,
                    setter: setter as AgentSetting["setter"],
                  }),
                })
              }
            />
          </FormField>
        </FieldGroup>
      ))}
      <Add
        label={t("agents.addSetting")}
        testId="agent-add-setting"
        onAdd={() =>
          onChange({
            settings: [
              ...agent.settings,
              {
                name: "",
                type: "text",
                default: startValue("text", []),
                options: [],
                setter: "person",
              },
            ],
          })
        }
      />
    </>
  );
}

/** The form's fields, those of the section in view (`FormSections`). */
export function AgentFields(props: EssentialsProps) {
  return (
    <>
      <FormSection id="command">
        <DefinitionFields {...props} />
      </FormSection>
      <FormSection id="steps">
        <StepsFields
          agent={props.agent}
          onChange={props.onChange}
          takes={props.choices.commandArguments}
        />
      </FormSection>
      <FormSection id="instructions">
        <InstructionFields {...props} />
      </FormSection>
      <FormSection id="contract">
        <ContractFields {...props} />
      </FormSection>
      <FormSection id="page">
        <PageFields {...props} />
      </FormSection>
    </>
  );
}
