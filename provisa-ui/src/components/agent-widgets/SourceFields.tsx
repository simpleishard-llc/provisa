// Copyright (c) 2026 Kenneth Stott
// Canary: c71e5a03-9b2d-4f68-a14e-5d8b0e3f6a91
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2465 (ONE CHART WIDGET, TWO SOURCES): the fields of an agent's form that say what a data
// widget reads and which page values narrow it.

import { NumberInput, TextInput } from "@mantine/core";
import { useTranslation } from "react-i18next";
import type { AgentBlock, AgentDefinition, WidgetParameter, WidgetSource } from "../../api/agents";
import { CodeEditorField } from "../CodeEditorField";
import { FormField } from "../form/FormLayout";
import { MultiSelect } from "../MultiSelect";
import { Select, TagsInput } from "../Select";
import { useTables } from "../../hooks/useTableQueries";
import { pageValueNames } from "../../pages/agents/agentDraft";

/** A data widget's source (REQ-2465): a view, a metric or an entity by its name, or a query kept in
 *  the block with the page values bound to its $1, $2... */
export function SourceFields({
  parameter,
  value,
  agent,
  onChange,
}: {
  parameter: WidgetParameter;
  value: WidgetSource | null;
  agent: AgentDefinition;
  onChange: (value: WidgetSource | null) => void;
}) {
  const { t } = useTranslation();
  const { tables } = useTables({ inPage: true });
  const source = value ?? null;
  const kinds = [
    ...(parameter.required ? [] : [{ value: "", label: t("agents.source_none") }]),
    ...parameter.options.map((o) => ({ value: o, label: t(`agents.source_${o}`) })),
  ];
  const put = (changed: Partial<WidgetSource>) => onChange({ ...source!, ...changed });
  return (
    <>
      <FormField size="medium" help={t("agents.dataSourceHelp")} docs="define-an-agent/#blocks">
        <Select
          label={t("agents.dataSource")}
          data={kinds}
          value={source === null ? "" : source.kind}
          allowDeselect={false}
          onChange={(kind) =>
            onChange(
              kind === "" || kind === null
                ? null
                : { kind: kind as WidgetSource["kind"], name: "", sql: "", values: [], by: [] },
            )
          }
        />
      </FormField>
      {source !== null && source.kind === "query" && (
        <>
          <FormField size="full" hint={t("agents.sourceSqlHelp")}>
            <CodeEditorField
              label={t("agents.sourceSql")}
              language="sql"
              tables={tables}
              required
              value={source.sql}
              onChange={(sql) => put({ sql })}
            />
          </FormField>
          <FormField
            size="medium"
            help={t("agents.sourceValuesHelp")}
            docs="define-an-agent/#blocks"
          >
            <MultiSelect
              label={t("agents.sourceValues")}
              options={pageValueNames(agent.layout).map((v) => ({ id: v, label: v }))}
              value={source.values}
              onChange={(values) => put({ values })}
            />
          </FormField>
        </>
      )}
      {source !== null && source.kind !== "query" && (
        <FormField size="medium">
          <TextInput
            label={t("agents.sourceName")}
            required
            value={source.name}
            onChange={(e) => put({ name: e.currentTarget.value })}
          />
        </FormField>
      )}
      {source !== null && source.kind === "metric" && (
        <FormField size="medium" help={t("agents.sourceByHelp")} docs="define-an-agent/#blocks">
          <TagsInput
            label={t("agents.sourceBy")}
            value={source.by}
            onChange={(by) => put({ by })}
          />
        </FormField>
      )}
    </>
  );
}

/** Which column each page value narrows a source by: one field per page value, empty for none. */
export function FiltersFields({
  value,
  agent,
  onChange,
}: {
  value: Record<string, string>;
  agent: AgentDefinition;
  onChange: (value: Record<string, string>) => void;
}) {
  const { t } = useTranslation();
  const columnOf = (name: string) => Object.entries(value).find(([, v]) => v === name)?.[0] ?? "";
  return pageValueNames(agent.layout).map((name) => (
    <FormField
      size="medium"
      key={name}
      help={t("agents.filterColumnHelp")}
      docs="define-an-agent/#blocks"
    >
      <TextInput
        label={t("agents.filterColumn", { value: name })}
        value={columnOf(name)}
        onChange={(e) => {
          const column = e.currentTarget.value.trim();
          const rest = Object.entries(value).filter(([, v]) => v !== name);
          onChange(Object.fromEntries(column === "" ? rest : [...rest, [column, name]]));
        }}
      />
    </FormField>
  ));
}

/** One parameter of a data widget or a filter, as a field of its type. */
export function DataParameterField({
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
  if (parameter.type === "value")
    return (
      <FormField size="medium" help={t("agents.parameter_keyHelp")} docs="define-an-agent/#blocks">
        <Select
          label={label}
          required={parameter.required}
          data={pageValueNames(agent.layout)}
          value={value === null ? null : String(value) || null}
          allowDeselect={false}
          onChange={onChange}
        />
      </FormField>
    );
  if (parameter.type === "source")
    return (
      <SourceFields
        parameter={parameter}
        value={value as WidgetSource | null}
        agent={agent}
        onChange={onChange}
      />
    );
  if (parameter.type === "filters") {
    // Only a view or a metric is narrowed by columns; a query binds its page values itself.
    const source = block.parameters.source as WidgetSource | null | undefined;
    if (source === null || source === undefined || !["view", "metric"].includes(source.kind))
      return null;
    return (
      <FiltersFields value={value as Record<string, string>} agent={agent} onChange={onChange} />
    );
  }
  if (parameter.type === "list")
    return (
      <FormField size="medium">
        <TagsInput label={label} value={value as string[]} onChange={onChange} />
      </FormField>
    );
  if (parameter.type === "typed") {
    // A filter's default, of the type the filter is.
    const typed = block.parameters.type;
    if (typed === "number")
      return (
        <FormField size="short">
          <NumberInput
            label={label}
            value={(value as number | null) ?? ""}
            onChange={(n) => onChange(typeof n === "number" ? n : null)}
          />
        </FormField>
      );
    return (
      <FormField size="medium">
        <TextInput
          label={label}
          type={typed === "date" ? "date" : "text"}
          value={(value as string | null) ?? ""}
          onChange={(e) => onChange(e.currentTarget.value === "" ? null : e.currentTarget.value)}
        />
      </FormField>
    );
  }
}
