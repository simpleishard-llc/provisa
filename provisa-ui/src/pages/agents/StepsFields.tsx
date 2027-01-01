// Copyright (c) 2026 Kenneth Stott
// Canary: 88e4cace-4571-4d29-9d56-651da56eb0a1
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2479: the steps an agent is, in order: what does each, what it is given and the result it
// gives. While the agent is edited a step is added, moved, removed and edited here; a step the model
// does may name its provider and model.

import { useEffect, useState } from "react";
import { Button, Code, Loader, Menu, Title } from "@mantine/core";
import { ChevronDown } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { TFunction } from "i18next";
import type { ActionArg } from "../../api/actions";
import {
  fetchModelProviders,
  fetchProviderModels,
  type AgentDefinition,
  type AgentStep,
  type StepGiven,
} from "../../api/agents";
import { DetailFields, type DetailField } from "../../components/detail/DetailFields";
import { EntityLink } from "../../components/EntityLink";
import { FieldGroup, FormEntry, FormField, LabelWithHelp } from "../../components/form/FormLayout";
import { useFormRead } from "../../components/form/formRead";
import { Autocomplete, Select } from "../../components/Select";
import { moved, resultsReturned } from "./agentDraft";
import { MoveButtons, Remove } from "./fieldParts";
import { newStep, STEP_KINDS, type StepKind } from "./stepDraft";
import { StepEditor } from "./StepEditor";

type ModelStep = Extract<AgentStep, { does: "model" }>;

const why = (e: unknown) => (e instanceof Error ? e.message : String(e));

function given(t: TFunction, value: StepGiven): string {
  if (value === null || typeof value !== "object") return JSON.stringify(value);
  if ("ask" in value) return t("agents.givenAsk", { name: value.ask });
  if ("setting" in value) return t("agents.givenSetting", { name: value.setting });
  return t("agents.givenStep", {
    column: value.column,
    step: value.step,
    row: (value.row ?? 0) + 1,
  });
}

/** The names a text step writes: `${region}` of the ask, `{{sales...}}` of what was returned. */
function writtenIn(t: TFunction, text: string): string[] {
  const names = (pattern: RegExp) => [...new Set([...text.matchAll(pattern)].map((m) => m[1]))];
  return [
    ...names(/\$\{([a-z_][a-z0-9_]*)\}/g).map((name) => t("agents.givenAsk", { name })),
    ...names(/\{\{\s*([a-z_][a-z0-9_]*)/g).map((name) => t("agents.givenFigures", { name })),
  ];
}

/** What a step is given, one on each line. */
function inputsOf(t: TFunction, step: AgentStep, agent: AgentDefinition): string[] {
  if (step.does === "model")
    return [
      t("agents.question"),
      ...(agent.contract?.ask ?? []).map((v) => t("agents.givenAsk", { name: v.name })),
      ...agent.settings.map((s) => t("agents.givenSetting", { name: s.name })),
    ];
  if (step.does === "text") return writtenIn(t, step.text);
  if (step.does === "command")
    return Object.entries(step.arguments ?? {}).map(([name, v]) => `${name}: ${given(t, v)}`);
  const at = (label: string, v: StepGiven | undefined) =>
    v === undefined || v === null ? [] : [`${label}: ${given(t, v)}`];
  return [
    ...(step.params ?? []).map((v, i) => `$${i + 1}: ${given(t, v)}`),
    ...at(t("agents.stepLimit"), step.limit),
    ...at(t("agents.stepOffset"), step.offset),
  ];
}

const lines = (values: string[]) =>
  values.length === 0 ? null : values.map((v, i) => <div key={i}>{v}</div>);

function fieldsOf(
  t: TFunction,
  step: AgentStep,
  agent: AgentDefinition,
  read: boolean,
): DetailField[] {
  const what: DetailField[] = [];
  if (step.does === "query")
    what.push({ label: t("agents.stepDoes_query"), value: <Code block>{step.sql}</Code> });
  else if (step.does === "command")
    what.push({
      label: t("agents.stepDoes_command"),
      value: (
        <EntityLink kind="command" id={step.command}>
          {step.command}
        </EntityLink>
      ),
    });
  else if (step.does === "text")
    what.push({ label: t("agents.stepDoes_text"), value: <Code block>{step.text}</Code> });
  else if (read)
    what.push({
      label: t("agents.stepModel"),
      value:
        step.provider === undefined
          ? t("agents.organizationModel")
          : `${step.provider} · ${step.model}`,
    });
  const gives =
    step.does === "model"
      ? resultsReturned(agent.contract).map((r) => r.name)
      : [step.gives ?? t("agents.givesLater")];
  return [
    { label: t("agents.stepDoneBy"), value: t(`agents.stepBy_${step.does}`) },
    ...what,
    { label: t("agents.stepInputs"), value: lines(inputsOf(t, step, agent)) },
    { label: t("agents.stepResult"), value: lines(gives) },
  ];
}

/** The provider and model of a step the model does; none chosen, the organization's model. */
function ModelChoice({
  step,
  at,
  onChange,
}: {
  step: ModelStep;
  at: number;
  onChange: (step: ModelStep) => void;
}) {
  const { t } = useTranslation();
  const { provider } = step;
  const [providers, setProviders] = useState<string[]>([]);
  const [unlisted, setUnlisted] = useState<string>();
  // What each provider answered: its models, or why it listed none.
  const [answered, setAnswered] = useState<Record<string, { models: string[]; problem?: string }>>(
    {},
  );
  useEffect(() => {
    fetchModelProviders().then(setProviders, (e) => setUnlisted(why(e)));
  }, []);
  useEffect(() => {
    if (provider === undefined) return;
    let live = true;
    const answer = (a: { models: string[]; problem?: string }) =>
      live && setAnswered((was) => ({ ...was, [provider]: a }));
    fetchProviderModels(provider).then(
      (models) => answer({ models }),
      (e) => answer({ models: [], problem: why(e) }),
    );
    return () => {
      live = false;
    };
  }, [provider]);
  const known = provider === undefined ? undefined : answered[provider];
  // A provider named before and no longer set up is still what the step names.
  const listed =
    provider === undefined || providers.includes(provider) ? providers : [...providers, provider];
  return (
    <FieldGroup row>
      <FormField
        size="medium"
        hint={unlisted ?? t("agents.stepProviderHint")}
        help={t("agents.stepProviderHelp")}
        docs="define-an-agent/#steps"
      >
        <Select
          label={t("agents.stepProvider")}
          placeholder={t("agents.organizationModel")}
          data={listed}
          value={provider ?? null}
          clearable
          onChange={(v) =>
            onChange({
              name: step.name,
              does: "model",
              ...(v === null ? {} : { provider: v, model: "" }),
            })
          }
          data-testid={`agent-step-${at}-provider`}
        />
      </FormField>
      {provider !== undefined && (
        <FormField
          size="medium"
          hint={known?.problem}
          help={t("agents.stepModelHelp")}
          docs="define-an-agent/#steps"
        >
          <Autocomplete
            label={t("agents.stepModel")}
            required
            data={known?.models ?? []}
            value={step.model ?? ""}
            onChange={(model) => onChange({ ...step, model })}
            rightSection={known === undefined ? <Loader size="xs" /> : undefined}
            data-testid={`agent-step-${at}-model`}
          />
        </FormField>
      )}
    </FieldGroup>
  );
}

/** Adds a step at the end, of the kind chosen. */
function AddStep({ onAdd }: { onAdd: (kind: StepKind) => void }) {
  const { t } = useTranslation();
  return (
    <FormField size="full">
      <Menu position="bottom-start">
        <Menu.Target>
          <Button
            variant="subtle"
            size="xs"
            rightSection={<ChevronDown size={14} />}
            data-testid="agent-add-step"
          >
            {t("agents.addStep")}
          </Button>
        </Menu.Target>
        <Menu.Dropdown>
          {STEP_KINDS.map((kind) => (
            <Menu.Item
              key={kind}
              onClick={() => onAdd(kind)}
              data-testid={`agent-add-step-${kind}`}
            >
              {t(`agents.stepBy_${kind}`)}
            </Menu.Item>
          ))}
        </Menu.Dropdown>
      </Menu>
    </FormField>
  );
}

export function StepsFields({
  agent,
  onChange,
  takes,
}: {
  agent: AgentDefinition;
  onChange: (change: Partial<AgentDefinition>) => void;
  /** The arguments each command takes, by its name. */
  takes: Readonly<Record<string, ActionArg[]>>;
}) {
  const { t } = useTranslation();
  const read = useFormRead();
  const { plan } = agent;
  const onPlan = (next: AgentStep[]) => onChange({ plan: next });
  const heading = (step: AgentStep, i: number) =>
    t("agents.stepHeading", { number: i + 1, name: step.name });
  if (read)
    return (
      <>
        {plan.map((step, i) => (
          <div
            key={i}
            className="form-field form-field--full agent-step"
            data-testid={`agent-step-${i}`}
          >
            <Title order={6}>{heading(step, i)}</Title>
            <DetailFields fields={fieldsOf(t, step, agent, true)} />
          </div>
        ))}
      </>
    );
  return (
    <>
      {plan.map((step, i) => (
        <FormEntry key={i} data-testid={`agent-step-${i}`}>
          <FieldGroup row>
            <FormField size="full">
              <div className="agent-layout-block__head">
                <Title order={6}>
                  <LabelWithHelp
                    label={heading(step, i)}
                    help={t("agents.stepHelp")}
                    docs="define-an-agent/#steps"
                  />
                </Title>
                <MoveButtons
                  what={step.name}
                  at={i}
                  count={plan.length}
                  onMove={(to) => onPlan(moved(plan, i, to))}
                />
                <Remove what={step.name} onRemove={() => onPlan(plan.filter((_, n) => n !== i))} />
              </div>
            </FormField>
          </FieldGroup>
          <StepEditor agent={agent} at={i} takes={takes} onPlan={onPlan} />
          {step.does === "model" && (
            <>
              <ModelChoice
                step={step}
                at={i}
                onChange={(next) => onPlan(plan.map((s, n) => (n === i ? next : s)))}
              />
              <div className="form-field form-field--full">
                <DetailFields fields={fieldsOf(t, step, agent, false)} />
              </div>
            </>
          )}
        </FormEntry>
      ))}
      <AddStep onAdd={(kind) => onPlan([...plan, newStep(kind, agent)])} />
    </>
  );
}
