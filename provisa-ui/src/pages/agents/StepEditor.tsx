// Copyright (c) 2026 Kenneth Stott
// Canary: cd3a5181-b940-454c-be8a-00fd85328483
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2479: one step of an agent as its form edits it: its name, what it runs, the values it is given
// and the result it gives. A value is typed in, or taken from the ask, a setting or a step before it.

import { useState } from "react";
import { NumberInput, Switch, TextInput, Textarea } from "@mantine/core";
import { useTranslation } from "react-i18next";
import type { AgentDefinition, AgentStep, StepGiven } from "../../api/agents";
import type { ActionArg } from "../../api/actions";
import { CodeEditorField } from "../../components/CodeEditorField";
import { FieldGroup, FormChecks, FormField } from "../../components/form/FormLayout";
import { Select } from "../../components/Select";
import { useTables } from "../../hooks/useTableQueries";
import {
  QUESTION,
  parametersOf,
  renamed,
  resultsGivenBy,
  withParameter,
  type CommandStep,
  type QueryStep,
  type TextStep,
} from "./stepDraft";

const DOCS = "define-an-agent/#steps";

/** What a value a step is given can be taken from: the ask, the settings and the steps before it. */
interface Sources {
  ask: string[];
  settings: string[];
  steps: string[];
}

type Typed = "text" | "number" | "boolean";
const TYPED: readonly Typed[] = ["text", "number", "boolean"];
const BLANK: Readonly<Record<Typed, StepGiven>> = { text: "", number: 0, boolean: false };

/** The choice that names where `value` comes from; null for one not given. */
function originOf(value: StepGiven | undefined): string | null {
  if (value === null || value === undefined) return null;
  if (typeof value !== "object")
    return `typed:${typeof value === "string" ? "text" : typeof value}`;
  if ("ask" in value) return `ask:${value.ask}`;
  if ("setting" in value) return `setting:${value.setting}`;
  return `step:${value.step}`;
}

/** The value a choice starts as. */
function startOf(origin: string): StepGiven {
  const colon = origin.indexOf(":");
  const [from, name] = [origin.slice(0, colon), origin.slice(colon + 1)];
  if (from === "ask") return { ask: name };
  if (from === "setting") return { setting: name };
  if (from === "step") return { step: name, column: "" };
  return BLANK[name as Typed];
}

/** A number of a value. Emptied, the value stays as it was until a digit is typed, and the field
 *  shows it again when it is left. What is typed shows only while it stands for this value: another
 *  step moved here, or another step picked, shows its own. */
function TypedNumber({
  label,
  value,
  min,
  onChange,
  testId,
}: {
  label: string;
  value: number;
  min?: number;
  onChange: (value: number) => void;
  testId: string;
}) {
  const [typed, setTyped] = useState<{ text: number | string; value: number }>();
  return (
    <FormField size="short">
      <NumberInput
        label={label}
        min={min}
        allowDecimal={min === undefined}
        value={typed?.value === value ? typed.text : value}
        onChange={(v) => {
          const kept = v === "" || (min !== undefined && Number(v) < min);
          setTyped({ text: v, value: kept ? value : Number(v) });
          if (!kept) onChange(Number(v));
        }}
        onBlur={() => setTyped(undefined)}
        data-testid={testId}
      />
    </FormField>
  );
}

/** One value a step is given: where it comes from, and what is typed for it. */
function GivenField({
  label,
  hint,
  value,
  sources,
  typed = TYPED,
  required = false,
  onChange,
  testId,
}: {
  label: string;
  hint?: string;
  value: StepGiven | undefined;
  sources: Sources;
  /** The kinds of value that may be typed in. */
  typed?: readonly Typed[];
  required?: boolean;
  /** Undefined for no value. */
  onChange: (value: StepGiven | undefined) => void;
  testId: string;
}) {
  const { t } = useTranslation();
  const origin = originOf(value);
  const from = (kind: string, names: string[]) =>
    names.map((n) => ({ value: `${kind}:${n}`, label: n }));
  const groups = [
    {
      group: t("agents.givenTyped"),
      items: typed.map((k) => ({ value: `typed:${k}`, label: t(`agents.type_${k}`) })),
    },
    {
      group: t("agents.givenFromAsk"),
      items: sources.ask.map((n) => ({
        value: `ask:${n}`,
        label: n === QUESTION ? t("agents.question") : n,
      })),
    },
    { group: t("agents.settings"), items: from("setting", sources.settings) },
    { group: t("agents.givenFromStep"), items: from("step", sources.steps) },
  ].filter((g) => g.items.length > 0);
  // What it names and is no longer offered (a step moved after it) is still what it names.
  const offered = groups.some((g) => g.items.some((i) => i.value === origin));
  const data =
    origin === null || offered
      ? groups
      : [
          ...groups,
          {
            group: t("agents.givenMissing"),
            items: [{ value: origin, label: origin.slice(origin.indexOf(":") + 1) }],
          },
        ];
  return (
    <FieldGroup row>
      <FormField size="medium" hint={hint} help={t("agents.givenHelp")} docs={DOCS}>
        <Select
          label={label}
          placeholder={t("agents.givenNone")}
          data={data}
          value={origin}
          required={required}
          clearable
          onChange={(v) => onChange(v === null ? undefined : startOf(v))}
          data-testid={testId}
        />
      </FormField>
      {typeof value === "string" && (
        <FormField size="medium">
          <TextInput
            label={t("agents.givenValue")}
            value={value}
            onChange={(e) => onChange(e.currentTarget.value)}
            data-testid={`${testId}-value`}
          />
        </FormField>
      )}
      {typeof value === "number" && (
        <TypedNumber
          label={t("agents.givenValue")}
          value={value}
          onChange={onChange}
          testId={`${testId}-value`}
        />
      )}
      {typeof value === "boolean" && (
        <FormChecks>
          <FormField size="short">
            <Switch
              label={t("agents.givenValue")}
              checked={value}
              onChange={(e) => onChange(e.currentTarget.checked)}
              data-testid={`${testId}-value`}
            />
          </FormField>
        </FormChecks>
      )}
      {value !== null && typeof value === "object" && "step" in value && (
        <>
          <FormField size="medium">
            <TextInput
              label={t("agents.parameter_column")}
              required
              value={value.column}
              onChange={(e) => onChange({ ...value, column: e.currentTarget.value })}
              data-testid={`${testId}-column`}
            />
          </FormField>
          <TypedNumber
            label={t("agents.givenRow")}
            min={1}
            value={(value.row ?? 0) + 1}
            onChange={(n) => onChange({ ...value, row: n - 1 })}
            testId={`${testId}-row`}
          />
        </>
      )}
    </FieldGroup>
  );
}

/** The result of the contract a step gives. One a step gives and the contract no longer returns is
 *  still shown. */
function GivesField({
  step,
  at,
  agent,
  onChange,
}: {
  step: QueryStep | CommandStep | TextStep;
  at: number;
  agent: AgentDefinition;
  onChange: (gives: string | null) => void;
}) {
  const { t } = useTranslation();
  const results = resultsGivenBy(step.does, agent.contract);
  const now = step.gives ? step.gives : null;
  return (
    <FormField size="medium" help={t("agents.stepGivesHelp")} docs={DOCS}>
      <Select
        label={t("agents.stepResult")}
        placeholder={step.does === "text" ? undefined : t("agents.givesLater")}
        data={now === null || results.includes(now) ? results : [...results, now]}
        value={now}
        required={step.does === "text"}
        clearable={step.does !== "text"}
        allowDeselect={step.does !== "text"}
        onChange={onChange}
        data-testid={`agent-step-${at}-gives`}
      />
    </FormField>
  );
}

interface EditorProps<S extends AgentStep> {
  step: S;
  at: number;
  agent: AgentDefinition;
  sources: Sources;
  onChange: (step: S) => void;
}

function QueryFields({ step, at, agent, sources, onChange }: EditorProps<QueryStep>) {
  const { t } = useTranslation();
  const { tables } = useTables({ inPage: true });
  const params = step.params ?? [];
  return (
    <>
      <FormField size="full" hint={t("agents.stepSqlHint")}>
        <CodeEditorField
          label={t("agents.stepDoes_query")}
          language="sql"
          tables={tables}
          required
          value={step.sql}
          onChange={(sql) => onChange({ ...step, sql })}
          data-testid={`agent-step-${at}-sql`}
        />
      </FormField>
      {parametersOf(step.sql).map((n) => (
        <GivenField
          key={n}
          label={`$${n}`}
          value={params[n - 1]}
          sources={sources}
          onChange={(v) => onChange({ ...step, params: withParameter(params, n, v ?? null) })}
          testId={`agent-step-${at}-param-${n}`}
        />
      ))}
      {(["limit", "offset"] as const).map((paged) => (
        <GivenField
          key={paged}
          label={t(paged === "limit" ? "agents.stepLimit" : "agents.stepOffset")}
          value={step[paged]}
          sources={sources}
          typed={["number"]}
          onChange={(v) => onChange({ ...step, [paged]: v ?? null })}
          testId={`agent-step-${at}-${paged}`}
        />
      ))}
      <GivesField
        step={step}
        at={at}
        agent={agent}
        onChange={(gives) => onChange({ ...step, gives })}
      />
    </>
  );
}

function CommandFields({
  step,
  at,
  agent,
  sources,
  onChange,
  takes,
}: EditorProps<CommandStep> & { takes: Readonly<Record<string, ActionArg[]>> }) {
  const { t } = useTranslation();
  const given = step.arguments ?? {};
  // A command this person does not see is not among them: what it takes is not known here.
  const known = takes[step.command];
  const declared = known ?? [];
  // One given and not declared (the command changed since) stays, to be taken out.
  const rest = Object.keys(given).filter((name) => !declared.some((a) => a.name === name));
  const used = agent.commands;
  const set = (name: string, value: StepGiven | undefined) => {
    const next = { ...given };
    if (value === undefined) delete next[name];
    else next[name] = value;
    onChange({ ...step, arguments: next });
  };
  return (
    <>
      <FormField size="medium" hint={t("agents.stepCommandHint")}>
        <Select
          label={t("agents.stepDoes_command")}
          required
          data={step.command === "" || used.includes(step.command) ? used : [...used, step.command]}
          value={step.command === "" ? null : step.command}
          allowDeselect={false}
          // Another command takes other arguments.
          onChange={(command) =>
            command !== null &&
            command !== step.command &&
            onChange({ ...step, command, arguments: {} })
          }
          data-testid={`agent-step-${at}-command`}
        />
      </FormField>
      {[...declared, ...rest.map((name): ActionArg => ({ name, type: "", default: null }))].map(
        (a) => (
          <GivenField
            key={a.name}
            label={a.name}
            hint={a.type !== "" ? a.type : known && t("agents.argumentUnknown")}
            value={given[a.name]}
            sources={sources}
            required={a.default === undefined}
            onChange={(v) => set(a.name, v)}
            testId={`agent-step-${at}-argument-${a.name}`}
          />
        ),
      )}
      <GivesField
        step={step}
        at={at}
        agent={agent}
        onChange={(gives) => onChange({ ...step, gives })}
      />
    </>
  );
}

function TextFields({ step, at, agent, onChange }: EditorProps<TextStep>) {
  const { t } = useTranslation();
  return (
    <>
      <FormField
        size="full"
        help={t("agents.stepTextHelp", { asked: "${region}", figure: "{{sales.0.total}}" })}
        docs={DOCS}
      >
        <Textarea
          label={t("agents.stepDoes_text")}
          required
          autosize
          minRows={3}
          value={step.text}
          onChange={(e) => onChange({ ...step, text: e.currentTarget.value })}
          data-testid={`agent-step-${at}-text`}
        />
      </FormField>
      <GivesField
        step={step}
        at={at}
        agent={agent}
        onChange={(gives) => gives !== null && onChange({ ...step, gives })}
      />
    </>
  );
}

/** A step's name. While it is typed, the steps that take a value from it are renamed from the plan
 *  as it was when the field was entered: a name half typed may be another step's. */
function NameField({
  plan,
  at,
  onPlan,
}: {
  plan: AgentStep[];
  at: number;
  onPlan: (plan: AgentStep[]) => void;
}) {
  const { t } = useTranslation();
  const [before, setBefore] = useState(plan);
  return (
    <FormField size="medium" hint={t("agents.stepNameHint")}>
      <TextInput
        label={t("agents.name")}
        required
        value={plan[at].name}
        onFocus={() => setBefore(plan)}
        onChange={(e) => onPlan(renamed(before, at, e.currentTarget.value))}
        data-testid={`agent-step-${at}-name`}
      />
    </FormField>
  );
}

/** The fields of the step at `at`. What a model step names is beside them (StepsFields). */
export function StepEditor({
  agent,
  at,
  takes,
  onPlan,
}: {
  agent: AgentDefinition;
  at: number;
  /** The arguments each command takes, by its name. */
  takes: Readonly<Record<string, ActionArg[]>>;
  onPlan: (plan: AgentStep[]) => void;
}) {
  const { plan } = agent;
  const step = plan[at];
  const of = {
    at,
    agent,
    sources: {
      ask: [QUESTION, ...(agent.contract?.ask ?? []).map((v) => v.name)],
      settings: agent.settings.map((s) => s.name),
      // A text returns no rows, so no step takes a value from it.
      steps: plan
        .slice(0, at)
        .filter((s) => s.does === "query" || s.does === "command")
        .map((s) => s.name),
    },
    onChange: (next: AgentStep) => onPlan(plan.map((s, i) => (i === at ? next : s))),
  };
  return (
    <>
      <NameField plan={plan} at={at} onPlan={onPlan} />
      {step.does === "query" && <QueryFields {...of} step={step} />}
      {step.does === "command" && <CommandFields {...of} step={step} takes={takes} />}
      {step.does === "text" && <TextFields {...of} step={step} />}
    </>
  );
}
