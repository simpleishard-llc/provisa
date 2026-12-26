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

import { useEffect, useState } from "react";
import {
  ActionIcon,
  Alert,
  Button,
  Checkbox,
  Divider,
  NumberInput,
  Switch,
  Text,
  TextInput,
  Textarea,
  Title,
} from "@mantine/core";
import { ArrowDown, ArrowUp, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import {
  fetchAgentWidgets,
  furtherValues,
  previewAgentPage,
  type AgentAskValue,
  type AgentBlock,
  type AgentContract,
  type AgentDefinition,
  type AgentPageLayout,
  type AgentSetting,
  type AgentSkill,
  type AgentValue,
  type AgentValueType,
  type AgentView,
  type AgentWidget,
  type BlockWidth,
  type WidgetParameter,
} from "../../api/agents";
import {
  FieldGroup,
  FormChecks,
  FormEntry,
  FormField,
  FormIdentifiers,
  FormLayout,
  FormSection,
} from "../../components/form/FormLayout";
import { useFormRead } from "../../components/form/formRead";
import { MultiSelect } from "../../components/MultiSelect";
import { Select } from "../../components/Select";
import { assignableDomainIds } from "../../lib/internalDomains";
import { CommandHintFields } from "../commands/CommandHints";
import type { RoleNode } from "../../components/restrictedToRoles";
import { AgentBlocks, LANGUAGE_NAMES } from "./AgentBlocks";
import { ImageSourceFields } from "./ImageSourceFields";
import {
  RESULT_TYPES,
  VALUE_TYPES,
  asSaved,
  imageOf,
  lackedByRoles,
  moved,
  newBlock,
  resultsFor,
  retyped,
  sampleVersion,
  startValue,
} from "./agentDraft";

export interface AgentFieldChoices {
  domains: string[];
  roles: string[];
  commands: string[];
  /** The agents there are, which are among the commands, and the roles as they inherit. */
  agents: AgentDefinition[];
  roleNodes: readonly RoleNode[];
}

interface FieldsProps {
  agent: AgentDefinition;
  onChange: (change: Partial<AgentDefinition>) => void;
  choices: AgentFieldChoices;
}

const same = (id: string) => ({ id, label: id });
/** The choices with what is already chosen among them, so nothing chosen is hidden. */
const withChosen = (choices: string[], chosen: string[]) =>
  [...new Set([...choices, ...chosen])].map(same);

/** What an agent must have to exist: its name, domain and roles. */
export function AgentEssentials({
  agent,
  onChange,
  choices,
  named = false,
}: FieldsProps & { /** It exists: its name is its address, and stays. */ named?: boolean }) {
  const { t } = useTranslation();
  return (
    <>
      {!named && (
        <FormIdentifiers>
          <FormField size="medium" hint={t("agents.nameHint")}>
            <TextInput
              label={t("agents.name")}
              required
              value={agent.name}
              onChange={(e) => onChange({ name: e.currentTarget.value })}
              data-testid="agent-name"
            />
          </FormField>
        </FormIdentifiers>
      )}
      <FormField size="medium">
        <Select
          label={t("agents.domain")}
          required
          data={assignableDomainIds(choices.domains)}
          value={agent.domainId || null}
          allowDeselect={false}
          onChange={(v) => onChange({ domainId: v ?? agent.domainId })}
          data-testid="agent-domain"
        />
      </FormField>
      <FormField size="medium" hint={t("agents.rolesHint")}>
        <MultiSelect
          label={t("agents.roles")}
          required
          options={withChosen(choices.roles, agent.roles)}
          value={agent.roles}
          onChange={(roles) => onChange({ roles })}
        />
      </FormField>
    </>
  );
}

function DefinitionFields(props: FieldsProps) {
  const { t } = useTranslation();
  const { agent, onChange, choices } = props;
  return (
    <>
      <AgentEssentials {...props} named />
      <FormField size="long">
        <TextInput
          label={t("agents.purpose")}
          value={agent.purpose ?? ""}
          onChange={(e) => onChange({ purpose: e.currentTarget.value })}
          data-testid="agent-purpose"
        />
      </FormField>
      <FormField size="medium">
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
      <FormField size="medium" hint={t("agents.commandsHint")}>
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
        <FormField size="short" help={t("agents.chatPageHelp")} docs="commands/">
          <Switch
            label={t("agents.chatPage")}
            checked={agent.chatPage}
            onChange={(e) => onChange({ chatPage: e.currentTarget.checked })}
            data-testid="agent-chat-page"
          />
        </FormField>
      </FormChecks>
      <CommandHintFields agent hints={agent.hints} onChange={(hints) => onChange({ hints })} />
      <FormField size="full">
        <Textarea
          label={t("agents.openingMessage")}
          autosize
          minRows={2}
          value={agent.openingMessage ?? ""}
          onChange={(e) => onChange({ openingMessage: e.currentTarget.value })}
          data-testid="agent-opening-message"
        />
      </FormField>
      <FormField size="full" hint={t("agents.onePerLine")}>
        <Textarea
          label={t("agents.suggestedQuestions")}
          autosize
          minRows={2}
          value={agent.suggestedQuestions.join("\n")}
          onChange={(e) => onChange({ suggestedQuestions: e.currentTarget.value.split("\n") })}
          data-testid="agent-suggested-questions"
        />
      </FormField>
    </>
  );
}

/** Takes an entry of a list out of it. Not drawn where the form is read. */
function Remove({ what, onRemove }: { what: string; onRemove: () => void }) {
  const { t } = useTranslation();
  if (useFormRead()) return null;
  return (
    <ActionIcon
      variant="subtle"
      color="red"
      aria-label={t("agents.remove", { what })}
      onClick={onRemove}
    >
      <X size={14} />
    </ActionIcon>
  );
}

function Add({
  label,
  onAdd,
  testId,
  disabled,
}: {
  label: string;
  onAdd: () => void;
  testId: string;
  disabled?: boolean;
}) {
  if (useFormRead()) return null;
  return (
    <FormField size="full">
      <Button variant="subtle" size="xs" onClick={onAdd} disabled={disabled} data-testid={testId}>
        {label}
      </Button>
    </FormField>
  );
}

/** The heading of a list; read, as every form read heads its fields, and none over no entries. */
function ListHeading({ children, count }: { children: string; count: number }) {
  if (useFormRead())
    return count === 0 ? null : (
      <FormField size="full">
        <Divider label={children} />
      </FormField>
    );
  return (
    <FormField size="full">
      <Title order={5}>{children}</Title>
    </FormField>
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
        docs="commands/"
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
      <FormField size="full" hint={t("agents.updateWhenHint")}>
        <Textarea
          label={t("agents.updateWhen")}
          autosize
          minRows={2}
          value={agent.updateWhen ?? ""}
          onChange={(e) => onChange({ updateWhen: e.currentTarget.value })}
          data-testid="agent-update-when"
        />
      </FormField>
      <ListHeading count={agent.skills.length}>{t("agents.skills")}</ListHeading>
      {agent.skills.map((skill, i) => {
        const files = Object.entries(skill.files);
        const setFiles = (next: [string, string][]) =>
          setSkill(i, { ...skill, files: Object.fromEntries(next) });
        return (
          <FormEntry key={i} data-testid={`agent-skill-${i}`}>
            <FieldGroup row>
              <FormField size="medium">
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
          data={options}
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
      <ListHeading count={contract.results.length}>{t("agents.results")}</ListHeading>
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
          <FormField size="long">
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

      <ListHeading count={contract.ask.length}>{t("agents.askValues")}</ListHeading>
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

      <ListHeading count={agent.settings.length}>{t("agents.settings")}</ListHeading>
      {agent.settings.map((s, i) => (
        <FieldGroup row key={i} data-testid={`agent-setting-${i}`}>
          <TypedFields
            value={s}
            needsDefault
            at={i}
            onRemove={() => onChange({ settings: without(agent.settings, i) })}
            onChange={(next) => onChange({ settings: at(agent.settings, i, next) })}
          />
          <FormField size="medium">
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

/** The views a page may offer, the one it opens in first; none, as its contract gives them. */
const VIEW_CHOICES: Record<string, AgentView[]> = {
  automatic: [],
  results_chat: ["results", "chat"],
  chat_results: ["chat", "results"],
  results: ["results"],
  chat: ["chat"],
};

const WIDTHS: readonly BlockWidth[] = ["whole", "half", "third"];

/** One parameter of a block, as a field of the parameter's type. */
function ParameterField({
  parameter,
  value,
  agent,
  onChange,
}: {
  parameter: WidgetParameter;
  value: unknown;
  agent: AgentDefinition;
  onChange: (value: unknown) => void;
}) {
  const { t } = useTranslation();
  const label = t(`agents.parameter_${parameter.name}`);
  if (parameter.type === "boolean")
    return (
      <FormField size="short">
        <Checkbox
          label={label}
          checked={value === true}
          onChange={(e) => onChange(e.currentTarget.checked)}
        />
      </FormField>
    );
  if (parameter.type === "text")
    return (
      <FormField size="long">
        <TextInput
          label={label}
          required={parameter.required}
          value={String(value)}
          onChange={(e) => onChange(e.currentTarget.value)}
        />
      </FormField>
    );
  if (parameter.type === "choices")
    return (
      <FormField size="medium">
        <MultiSelect
          label={label}
          options={parameter.options.map((o) => ({ id: o, label: LANGUAGE_NAMES[o] }))}
          value={value as string[]}
          onChange={onChange}
        />
      </FormField>
    );
  const data =
    parameter.type === "choice"
      ? parameter.options.map((o) => ({ value: o, label: t(`agents.option_${o}`) }))
      : parameter.type === "setting"
        ? agent.settings.map((s) => s.name)
        : resultsFor(agent.contract, parameter.result_type);
  return (
    <FormField size="medium">
      <Select
        label={label}
        required={parameter.required}
        data={data}
        value={String(value) || null}
        allowDeselect={false}
        onChange={onChange}
      />
    </FormField>
  );
}

function LayoutBlockFields({
  block,
  at,
  count,
  widgets,
  agent,
  onChange,
  onMove,
  onRemove,
}: {
  block: AgentBlock;
  at: number;
  count: number;
  widgets: AgentWidget[];
  agent: AgentDefinition;
  onChange: (block: AgentBlock) => void;
  onMove: (to: number) => void;
  onRemove: () => void;
}) {
  const { t } = useTranslation();
  const read = useFormRead();
  const widget = widgets.find((w) => w.name === block.widget);
  const name = t(`agents.widget_${block.widget}`);
  return (
    <FieldGroup row data-testid={`agent-layout-block-${at}`}>
      {read ? (
        <ListHeading count={1}>{t("agents.block", { number: at + 1 })}</ListHeading>
      ) : (
        <FormField size="full">
          <div className="agent-layout-block__head">
            <Title order={6}>{t("agents.block", { number: at + 1 })}</Title>
            <ActionIcon
              variant="subtle"
              aria-label={t("agents.moveUp", { what: name })}
              disabled={at === 0}
              onClick={() => onMove(at - 1)}
            >
              <ArrowUp size={14} />
            </ActionIcon>
            <ActionIcon
              variant="subtle"
              aria-label={t("agents.moveDown", { what: name })}
              disabled={at === count - 1}
              onClick={() => onMove(at + 1)}
            >
              <ArrowDown size={14} />
            </ActionIcon>
            <Remove what={name} onRemove={onRemove} />
          </div>
        </FormField>
      )}
      <FormField size="medium">
        <Select
          label={t("agents.type")}
          data={widgets.map((w) => ({ value: w.name, label: t(`agents.widget_${w.name}`) }))}
          value={block.widget}
          allowDeselect={false}
          onChange={(chosen) =>
            onChange({
              ...newBlock(
                widgets.find((w) => w.name === chosen)!,
                agent,
              ),
              width: block.width,
            })
          }
        />
      </FormField>
      <FormField size="short">
        <Select
          label={t("agents.width")}
          data={WIDTHS.map((w) => ({ value: w, label: t(`agents.width_${w}`) }))}
          value={block.width}
          allowDeselect={false}
          onChange={(width) => onChange({ ...block, width: width as BlockWidth })}
        />
      </FormField>
      {widget?.parameters.map((p) => (
        <ParameterField
          key={p.name}
          parameter={p}
          value={p.name in block.parameters ? block.parameters[p.name] : p.default}
          agent={agent}
          onChange={(value) =>
            onChange({ ...block, parameters: { ...block.parameters, [p.name]: value } })
          }
        />
      ))}
    </FieldGroup>
  );
}

interface Drawn {
  of: AgentDefinition;
  page: AgentPageLayout;
  contract: AgentContract;
}

/** The page `agent` would draw, asked of the server as the form changes; the last good one stands,
 *  with why, while the agent as typed is refused. */
function useDrawnPage(agent: AgentDefinition): { drawn: Drawn | null; refused: string | null } {
  const [drawn, setDrawn] = useState<Drawn | null>(null);
  const [refused, setRefused] = useState<string | null>(null);
  const text = JSON.stringify(asSaved(agent));
  useEffect(() => {
    let live = true;
    const asked = setTimeout(() => {
      const of = JSON.parse(text) as AgentDefinition;
      previewAgentPage(of).then(
        (made) => {
          if (!live) return;
          setDrawn({ of, ...made });
          setRefused(null);
        },
        (e) => live && setRefused(e instanceof Error ? e.message : String(e)),
      );
    }, 300);
    return () => {
      live = false;
      clearTimeout(asked);
    };
  }, [text]);
  return { drawn, refused };
}

/** The page the layout makes, with sample results: a picture of it, nothing in it can be used. */
function LiveView({ drawn, refused }: ReturnType<typeof useDrawnPage>) {
  const { t } = useTranslation();
  return (
    <section className="agent-live" aria-label={t("agents.liveView")} data-testid="agent-live-view">
      <Title order={5}>{t("agents.liveView")}</Title>
      {refused !== null && (
        <Alert color="yellow" data-testid="agent-live-refused">
          {refused}
        </Alert>
      )}
      {drawn !== null && (
        <div inert>
          <AgentBlocks
            // Its blocks start from their parameters, so a changed layout is drawn anew.
            key={JSON.stringify(drawn.page)}
            blocks={drawn.page.layout}
            of={{
              offer: {
                ...drawn.of,
                domains: [drawn.of.domainId, ...drawn.of.otherDomains],
                uri: "",
              },
              page: drawn.page,
              ask: furtherValues(drawn.page, drawn.contract),
              version: sampleVersion(drawn.contract, t("agents.sample")),
              made: { question: t("agents.sampleQuestion"), plan: undefined },
              changed: new Set(),
              onSeen: () => {},
              held: true,
              onAsk: () => {},
              onSetting: () => {},
              domains: null,
              onDomains: () => {},
              conversation: () => (
                <Text size="sm" c="dimmed" className="agent-live__chat">
                  {t("agents.conversationHere")}
                </Text>
              ),
            }}
          />
        </div>
      )}
    </section>
  );
}

function PageFields({ agent, onChange }: FieldsProps) {
  const { t } = useTranslation();
  const read = useFormRead();
  const [widgets, setWidgets] = useState<AgentWidget[]>([]);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    fetchAgentWidgets().then(setWidgets, (e) =>
      setError(e instanceof Error ? e.message : String(e)),
    );
  }, []);
  const seen = useDrawnPage(agent);
  const set = (layout: AgentBlock[]) => onChange({ layout });
  const views = Object.keys(VIEW_CHOICES).find(
    (k) => VIEW_CHOICES[k].join() === agent.views.join(),
  )!;
  return (
    <FormField size="full">
      {/* Read, it is a field of the read view, which draws nothing else. */}
      <div className={read ? "form-field form-field--full agent-layout-room" : "agent-layout-room"}>
        <div className="agent-layout">
          <div className={read ? "form-layout form-read" : undefined}>
            <FormLayout>
              <FormField size="medium">
                <Select
                  label={t("agents.views")}
                  data={Object.keys(VIEW_CHOICES).map((v) => ({
                    value: v,
                    label: t(`agents.views_${v}`),
                  }))}
                  value={views}
                  allowDeselect={false}
                  onChange={(v) => onChange({ views: VIEW_CHOICES[v!] })}
                  data-testid="agent-views"
                />
              </FormField>
              {error !== null && (
                <Alert
                  color="red"
                  className="form-field form-field--full"
                  data-testid="agent-widgets-error"
                >
                  {error}
                </Alert>
              )}
              {agent.layout.length === 0 && (
                <Text
                  size="sm"
                  c="dimmed"
                  className="form-field form-field--full"
                  data-testid="agent-plain-page"
                >
                  {t("agents.plainPage")}
                </Text>
              )}
              {/* A block is edited by what its widget takes, so once the widgets are read. */}
              {(widgets.length === 0 ? [] : agent.layout).map((block, i) => (
                <LayoutBlockFields
                  key={i}
                  block={block}
                  at={i}
                  count={agent.layout.length}
                  widgets={widgets}
                  agent={agent}
                  onChange={(next) => set(agent.layout.map((b, n) => (n === i ? next : b)))}
                  onMove={(to) => set(moved(agent.layout, i, to))}
                  onRemove={() => set(agent.layout.filter((_, n) => n !== i))}
                />
              ))}
              {agent.layout.length === 0 ? (
                <Add
                  label={t("agents.startLayout")}
                  testId="agent-start-layout"
                  disabled={seen.drawn === null}
                  onAdd={() => set(seen.drawn!.page.layout)}
                />
              ) : (
                <Add
                  label={t("agents.addBlock")}
                  testId="agent-add-block"
                  disabled={widgets.length === 0}
                  onAdd={() => set([...agent.layout, newBlock(widgets[0], agent)])}
                />
              )}
            </FormLayout>
          </div>
          {(!read || agent.chatPage) && <LiveView {...seen} />}
        </div>
      </div>
    </FormField>
  );
}

/** The form's fields, those of the section in view (`FormSections`). */
export function AgentFields(props: FieldsProps) {
  return (
    <>
      <FormSection id="command">
        <DefinitionFields {...props} />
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
