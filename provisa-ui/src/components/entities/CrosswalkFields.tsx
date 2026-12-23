// Copyright (c) 2026 SimpleIsHard LLC
// Canary: e2ef729e-a4dc-4c70-b5ec-e69df0dc47b7
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-20, THE MDM ADAPTER IS BACK IN SCOPE, THE WIZARD STAYS DEFERRED): an
// entity's cross-reference adapters in its edit form, declared directly by the steward: the
// cross-reference table, its golden-id, source-system, optional source-table and source-key
// columns, and the map from each source-system (and source-table) value to a registered table
// with its key decoding (the table's one key column, a cast; or its key columns in order and a
// separator). The pickers offer the readable, published tables of business domains, none
// parameterized. An adapter in a domain the editor cannot read is kept in its place, unnamed, and
// may be removed. No wizard proposes anything: what the steward picks is what is saved.

import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { ActionIcon, Button, Code, Group, List, Text, TextInput } from "@mantine/core";
import { X } from "lucide-react";
import { useTables } from "../../hooks/useAdminQueries";
import { isInternalDomain } from "../../lib/internalDomains";
import { isParameterized } from "../nativeParams";
import { catalogTableName, modelColumnName, modelTableLabel } from "../../naming";
import { MultiSelect } from "../MultiSelect";
import { Select } from "../Select";
import { FieldGroup, FormField, LabelWithHelp } from "../form/FormLayout";
import {
  crosswalkPlace,
  crosswalkPlaceOf,
  isAddedCrosswalk,
  type CrosswalkDraft,
  type CrosswalkPlace,
} from "./crosswalks";
import type { EntityCrosswalkMappingInput } from "../../api/entities";

/** A table or column as picked: its address or name, which the server finds it by, shown by the
 * name SQL serves it by. */
interface Named {
  value: string;
  label: string;
}

interface TableOption extends Named {
  columns: Named[];
  keys: Named[];
}

/** What the option of ``value`` is shown as; ``value`` itself for a table offered no longer. */
const labelOf = (options: Named[], value: string) =>
  options.find((o) => o.value === value)?.label ?? value;

/** The section's title, its explanation behind the (?) beside it. */
export function CrosswalksTitle() {
  const { t } = useTranslation();
  return (
    <LabelWithHelp
      label={t("entitiesPage.crosswalksTitle")}
      help={t("entitiesPage.crosswalksHelp")}
      docs="ontology/#the-same-entity-in-several-tables"
    />
  );
}

/** One adapter: its table and columns, and each source system with the table it maps to. */
export function CrosswalkLabel({ place }: { place: CrosswalkPlace | null }) {
  const { t } = useTranslation();
  if (place === null) {
    return (
      <Text fz="sm" c="dimmed">
        {t("entitiesPage.crosswalkHidden")}
      </Text>
    );
  }
  return (
    <Text fz="sm" component="span">
      <Code>{place.table}</Code>{" "}
      {t("entitiesPage.crosswalkColumns", {
        golden: place.golden,
        system: place.system,
        key: place.key,
      })}{" "}
      {place.mappings
        .map((m) =>
          t("entitiesPage.crosswalkMapping", {
            system: m.sourceTable === null ? m.system : `${m.system}/${m.sourceTable}`,
            table: m.table,
          }),
        )
        .join(", ")}
    </Text>
  );
}

export function CrosswalkFields({
  crosswalks,
  onChange,
}: {
  crosswalks: CrosswalkDraft[];
  onChange: (next: CrosswalkDraft[]) => void;
}) {
  const { t } = useTranslation();
  const { tables } = useTables({ inPage: true });
  // REQ-2382: business domains' tables only; a withdrawn table is read by no engine, and a
  // parameterized one cannot be read whole.
  const options = useMemo<TableOption[]>(() => {
    const out: TableOption[] = [];
    for (const tb of tables) {
      if (tb.withdrawn || isInternalDomain(tb.domainId) || isParameterized(tb)) continue;
      const named = (c: { columnName: string; alias?: string | null }) => ({
        value: c.columnName,
        label: modelColumnName(c),
      });
      out.push({
        value: catalogTableName(tb),
        label: modelTableLabel(tb),
        columns: (tb.columns ?? []).map(named),
        keys: (tb.columns ?? []).filter((c) => c.isPrimaryKey).map(named),
      });
    }
    return out.sort((a, b) => a.label.localeCompare(b.label));
  }, [tables]);
  const [table, setTable] = useState<string | null>(null);
  const [golden, setGolden] = useState<string | null>(null);
  const [system, setSystem] = useState<string | null>(null);
  const [sourceTable, setSourceTable] = useState<string | null>(null);
  const [key, setKey] = useState<string | null>(null);
  const [mappings, setMappings] = useState<EntityCrosswalkMappingInput[]>([]);
  const columnsOf = (value: string | null) => options.find((o) => o.value === value)?.columns ?? [];
  const columns = columnsOf(table);
  const placeOf = (d: CrosswalkDraft) => {
    if (!isAddedCrosswalk(d)) return crosswalkPlace(d);
    const of = columnsOf(d.table);
    return crosswalkPlaceOf({
      table: labelOf(options, d.table),
      golden_column: labelOf(of, d.golden_column),
      system_column: labelOf(of, d.system_column),
      key_column: labelOf(of, d.key_column),
      mappings: d.mappings.map((m) => ({ ...m, table: labelOf(options, m.table) })),
    });
  };
  const pick = (next: string | null) => {
    setTable(next);
    setGolden(null);
    setSystem(null);
    setSourceTable(null);
    setKey(null);
    setMappings([]);
  };
  const ready =
    table !== null && golden !== null && system !== null && key !== null && mappings.length > 0;
  const add = () => {
    if (!ready) return;
    onChange([
      ...crosswalks,
      {
        added: true,
        table,
        golden_column: golden,
        system_column: system,
        source_table_column: sourceTable,
        key_column: key,
        mappings: mappings.map((m) => ({
          ...m,
          source_table: sourceTable === null ? null : m.source_table,
        })),
      },
    ]);
    pick(null);
  };
  return (
    <>
      {crosswalks.length === 0 ? (
        <Text c="dimmed" fz="sm">
          {t("entitiesPage.noCrosswalks")}
        </Text>
      ) : (
        <List size="sm" data-testid="entity-edit-crosswalks">
          {crosswalks.map((d, i) => (
            <List.Item key={i} data-testid={`entity-edit-crosswalk-${i}`}>
              <Group gap="xs" wrap="nowrap">
                <CrosswalkLabel place={placeOf(d)} />
                <ActionIcon
                  variant="subtle"
                  size="sm"
                  aria-label={t("entitiesPage.removeCrosswalk")}
                  data-testid={`entity-edit-crosswalk-remove-${i}`}
                  onClick={() => onChange(crosswalks.filter((_, j) => j !== i))}
                >
                  <X size={12} />
                </ActionIcon>
              </Group>
            </List.Item>
          ))}
        </List>
      )}
      <FieldGroup row>
        <FormField size="medium">
          <Select
            label={t("entitiesPage.crosswalkTableLabel")}
            data={options}
            value={table}
            onChange={pick}
            searchable
            clearable
            data-testid="entity-edit-crosswalk-table"
          />
        </FormField>
        <FormField size="medium">
          <Select
            label={t("entitiesPage.crosswalkGoldenLabel")}
            data={columns}
            value={golden}
            onChange={setGolden}
            disabled={table === null}
            searchable
            data-testid="entity-edit-crosswalk-golden"
          />
        </FormField>
        <FormField size="medium">
          <Select
            label={t("entitiesPage.crosswalkSystemLabel")}
            data={columns}
            value={system}
            onChange={setSystem}
            disabled={table === null}
            searchable
            data-testid="entity-edit-crosswalk-system"
          />
        </FormField>
        <FormField size="medium">
          <Select
            label={t("entitiesPage.crosswalkSourceTableLabel")}
            data={columns}
            value={sourceTable}
            onChange={setSourceTable}
            disabled={table === null}
            searchable
            clearable
            data-testid="entity-edit-crosswalk-source-table"
          />
        </FormField>
        <FormField size="medium">
          <Select
            label={t("entitiesPage.crosswalkKeyLabel")}
            data={columns}
            value={key}
            onChange={setKey}
            disabled={table === null}
            searchable
            data-testid="entity-edit-crosswalk-key"
          />
        </FormField>
      </FieldGroup>
      {mappings.length > 0 && (
        <List size="sm" data-testid="entity-edit-crosswalk-mappings">
          {mappings.map((m, i) => (
            <List.Item key={i} data-testid={`entity-edit-crosswalk-mapping-${i}`}>
              <Group gap="xs" wrap="nowrap">
                <Text fz="sm" component="span">
                  {t("entitiesPage.crosswalkMapping", {
                    system: m.source_table === null ? m.system : `${m.system}/${m.source_table}`,
                    table: labelOf(options, m.table),
                  })}
                  {m.columns !== null &&
                    ` (${m.columns.map((c) => labelOf(columnsOf(m.table), c)).join(m.separator ?? "")})`}
                </Text>
                <ActionIcon
                  variant="subtle"
                  size="sm"
                  aria-label={t("entitiesPage.removeCrosswalkMapping")}
                  data-testid={`entity-edit-crosswalk-mapping-remove-${i}`}
                  onClick={() => setMappings(mappings.filter((_, j) => j !== i))}
                >
                  <X size={12} />
                </ActionIcon>
              </Group>
            </List.Item>
          ))}
        </List>
      )}
      <MappingAdder
        options={options}
        disabled={table === null}
        bySourceTable={sourceTable !== null}
        onAdd={(m) => setMappings([...mappings, m])}
      />
      <Group>
        <Button
          variant="default"
          disabled={!ready}
          onClick={add}
          data-testid="entity-edit-crosswalk-add"
        >
          {t("entitiesPage.addCrosswalk")}
        </Button>
      </Group>
    </>
  );
}

/** One source-system (and source-table) value mapped to a registered table, with its key
 *  decoding: none picked is the table's one key column; a composite key's columns are picked in
 *  the order their pieces appear, with the separator between them. */
function MappingAdder({
  options,
  disabled,
  bySourceTable,
  onAdd,
}: {
  options: TableOption[];
  disabled: boolean;
  bySourceTable: boolean;
  onAdd: (m: EntityCrosswalkMappingInput) => void;
}) {
  const { t } = useTranslation();
  const [system, setSystem] = useState("");
  const [sourceTable, setSourceTable] = useState("");
  const [table, setTable] = useState<string | null>(null);
  const [separator, setSeparator] = useState("");
  const [columns, setColumns] = useState<string[]>([]);
  const keys = options.find((o) => o.value === table)?.keys ?? [];
  const ready =
    !disabled &&
    system.trim() !== "" &&
    table !== null &&
    (!bySourceTable || sourceTable.trim() !== "");
  const add = () => {
    if (!ready) return;
    onAdd({
      system: system.trim(),
      source_table: bySourceTable ? sourceTable.trim() : null,
      table,
      separator: separator === "" ? null : separator,
      columns: columns.length > 0 ? columns : null,
    });
    setSystem("");
    setSourceTable("");
    setTable(null);
    setSeparator("");
    setColumns([]);
  };
  return (
    <>
      <FieldGroup row>
        <FormField size="medium">
          <TextInput
            label={t("entitiesPage.crosswalkMappingSystemLabel")}
            value={system}
            onChange={(e) => setSystem(e.currentTarget.value)}
            disabled={disabled}
            data-testid="entity-edit-crosswalk-mapping-system"
          />
        </FormField>
        {bySourceTable && (
          <FormField size="medium">
            <TextInput
              label={t("entitiesPage.crosswalkMappingSourceTableLabel")}
              value={sourceTable}
              onChange={(e) => setSourceTable(e.currentTarget.value)}
              disabled={disabled}
              data-testid="entity-edit-crosswalk-mapping-source-table"
            />
          </FormField>
        )}
        <FormField size="medium">
          <Select
            label={t("entitiesPage.crosswalkMappingTableLabel")}
            data={options}
            value={table}
            onChange={(v) => {
              setTable(v);
              setColumns([]);
            }}
            disabled={disabled}
            searchable
            clearable
            data-testid="entity-edit-crosswalk-mapping-table"
          />
        </FormField>
        <FormField size="medium">
          <MultiSelect
            label={t("entitiesPage.crosswalkMappingColumnsLabel")}
            ariaLabel={t("entitiesPage.crosswalkMappingColumnsLabel")}
            placeholder={t("entitiesPage.crosswalkMappingColumnsDefault")}
            options={keys.map((k) => ({ id: k.value, label: k.label }))}
            value={columns}
            onChange={setColumns}
            disabled={disabled || table === null}
          />
        </FormField>
        <FormField size="short">
          <TextInput
            label={t("entitiesPage.crosswalkMappingSeparatorLabel")}
            value={separator}
            onChange={(e) => setSeparator(e.currentTarget.value)}
            disabled={disabled}
            data-testid="entity-edit-crosswalk-mapping-separator"
          />
        </FormField>
      </FieldGroup>
      <Group>
        <Button
          variant="default"
          disabled={!ready}
          onClick={add}
          data-testid="entity-edit-crosswalk-mapping-add"
        >
          {t("entitiesPage.addCrosswalkMapping")}
        </Button>
      </Group>
    </>
  );
}
