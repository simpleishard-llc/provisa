// Copyright (c) 2026 Kenneth Stott
// Canary: f53fb419-57a0-4e2c-a492-44ae20bcaf1d
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The section Page of an agent's form (REQ-2465): the views its page offers and the blocks it is laid
// out in, beside a live view of it.

import { useEffect, useState } from "react";
import { Alert, Checkbox, Text, TextInput, Title } from "@mantine/core";
import { useTranslation } from "react-i18next";
import {
  fetchAgentWidgets,
  type AgentBlock,
  type AgentDefinition,
  type AgentView,
  type AgentWidget,
  type BlockWidth,
  type WidgetParameter,
} from "../../api/agents";
import { FieldGroup, FormField, FormLayout } from "../../components/form/FormLayout";
import { useFormRead } from "../../components/form/formRead";
import { MultiSelect } from "../../components/MultiSelect";
import { Select } from "../../components/Select";
import { DATA_PARAMETERS, withParameter } from "../../components/agent-widgets/pageValues";
import { DataParameterField } from "../../components/agent-widgets/SourceFields";
import { LiveView } from "./LiveView";
import { useDrawnPage } from "./useDrawnPage";
import { LANGUAGE_NAMES } from "./languages";
import { moved, newBlock, resultsFor } from "./agentDraft";
import { Add, type FieldsProps, ListHeading, MoveButtons, Remove } from "./fieldParts";

/** The views a page may offer, the one it opens in first; none, as its contract gives them. */
const VIEW_CHOICES: Record<string, AgentView[]> = {
  automatic: [],
  results_chat: ["results", "chat"],
  chat_results: ["chat", "results"],
  results: ["results"],
  chat: ["chat"],
};

const WIDTHS: readonly BlockWidth[] = ["whole", "half", "third"];

/** The parameters whose label alone does not say what they do. */
const HELPED_PARAMETERS = new Set(["source", "name", "route", "basis", "target"]);

/** One parameter of a block, as a field of the parameter's type. */
function ParameterField({
  parameter,
  value,
  block,
  agent,
  onChange,
}: {
  parameter: WidgetParameter;
  value: unknown;
  block: AgentBlock;
  agent: AgentDefinition;
  onChange: (value: unknown) => void;
}) {
  const { t } = useTranslation();
  const label = t(`agents.parameter_${parameter.name}`);
  const help = HELPED_PARAMETERS.has(parameter.name)
    ? t(`agents.parameter_${parameter.name}Help`)
    : undefined;
  if (DATA_PARAMETERS.has(parameter.type))
    return <DataParameterField {...{ parameter, value, block, agent, onChange }} />;
  if (parameter.type === "boolean")
    return (
      <FormField size="short" help={help} docs="define-an-agent/#blocks">
        <Checkbox
          label={label}
          checked={value === true}
          onChange={(e) => onChange(e.currentTarget.checked)}
        />
      </FormField>
    );
  if (parameter.type === "text")
    return (
      <FormField size="long" help={help} docs="define-an-agent/#blocks">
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
    <FormField size="medium" help={help} docs="define-an-agent/#blocks">
      <Select
        label={label}
        required={parameter.required}
        data={data}
        value={value === null ? null : String(value) || null}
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
            <MoveButtons what={name} at={at} count={count} onMove={onMove} />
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
          block={block}
          agent={agent}
          onChange={(value) => onChange(withParameter(block, widget, p.name, value))}
        />
      ))}
    </FieldGroup>
  );
}

export function PageFields({ agent, onChange }: FieldsProps) {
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
              <FormField
                size="medium"
                help={t("agents.viewsHelp")}
                docs="define-an-agent/#page-layout"
              >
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
