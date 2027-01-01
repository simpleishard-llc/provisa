// Copyright (c) 2026 Kenneth Stott
// Canary: a03f3a03-b6a1-4788-99c9-ce711ccd8264
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2234: the definition of a table in Register tables: what it reads, and its columns, read
// from the source (a sample, a Schema Registry, an index's mapping, a metric's labels) or written
// by hand. The form that shows it registers the table.

import { useState } from "react";
import { useTranslation } from "react-i18next";
import { FormField } from "./form/FormLayout";
import type { RequiredFieldProps } from "./form/useRequiredFields";
import {
  ActionIcon,
  Alert,
  Button,
  Checkbox,
  Group,
  Stack,
  Table,
  Text,
  TextInput,
} from "@mantine/core";
import { Select } from "./Select";
import { Trash2 } from "lucide-react";
import { discoverSourceSchema } from "../api/admin";
import { useSuggestColumnAliases } from "../hooks/useNameSuggestions";
import { toIrType } from "../irTypes";
import { DISCOVERABLE_TYPES, MAPPING_TYPES } from "../pages/sources/constants";
import {
  discoveryHints,
  READS_PATHS,
  rowColumns,
  type DefinitionField,
  type TableDefinition,
} from "../pages/tables/definedTables";
import { previewedColumns } from "../pages/tables/queryTables";
import { blankColumn, type ColumnForm } from "../pages/tables/types";
import { TableMappingBuilder } from "./TableMappingBuilder";
import { Tip } from "./Tip";
import { ListPager } from "./list/ListTable";
import { useListPage } from "./list/useListSortGroup";

interface DefinitionProps {
  sourceType: string;
  definition: TableDefinition;
  setDefinition: (definition: TableDefinition) => void;
  /** The form's required fields, by name: their marker and what they say when left empty. */
  required: (field: DefinitionField) => RequiredFieldProps;
}

interface SchemaDiscoveryProps extends DefinitionProps {
  sourceId: string;
  columns: ColumnForm[];
  setColumns: (columns: ColumnForm[]) => void;
  /** Who a column added or read is visible to. */
  roleIds: string[];
  irTypes: string[];
}

/** What a table that its source names reads: a collection, a table of a keyspace, a topic. */
function NamedTableFields({ sourceType, definition, setDefinition, required }: DefinitionProps) {
  const { t } = useTranslation();
  const text = (field: DefinitionField) => ({
    value: definition[field],
    onChange: (e: React.ChangeEvent<HTMLInputElement>) =>
      setDefinition({ ...definition, [field]: e.currentTarget.value }),
  });
  if (sourceType === "mongodb") {
    return (
      <FormField size="medium">
        <TextInput
          label={t("schemaDiscovery.collection")}
          {...text("collection")}
          {...required("collection")}
          placeholder={t("schemaDiscovery.collectionPlaceholder")}
        />
      </FormField>
    );
  }
  if (sourceType === "cassandra") {
    return (
      <>
        <FormField size="medium">
          <TextInput
            label={t("schemaDiscovery.keyspace")}
            {...text("keyspace")}
            {...required("keyspace")}
            placeholder={t("schemaDiscovery.keyspacePlaceholder")}
          />
        </FormField>
        <FormField size="medium">
          <TextInput
            label={t("schemaDiscovery.table")}
            {...text("table")}
            {...required("table")}
            placeholder={t("schemaDiscovery.tablePlaceholder")}
          />
        </FormField>
      </>
    );
  }
  // REQ-1767/REQ-150: a topic's columns come from the Schema Registry named here or on the source;
  // with neither, from a sample of its messages, read from the broker named here or the source's.
  return (
    <>
      <FormField size="medium">
        <TextInput
          label={t("schemaDiscovery.kafkaTopic")}
          {...text("topic")}
          placeholder={t("schemaDiscovery.kafkaTopicPlaceholder")}
          data-testid="discover-kafka-topic"
        />
      </FormField>
      <FormField size="long" hint={t("schemaDiscovery.kafkaSchemaRegistryUrlDescription")}>
        <TextInput
          label={t("schemaDiscovery.kafkaSchemaRegistryUrl")}
          {...text("registryUrl")}
          placeholder={t("schemaDiscovery.kafkaSchemaRegistryUrlPlaceholder")}
          data-testid="discover-kafka-registry-url"
        />
      </FormField>
      <FormField
        size="long"
        docs="sources/#kafka-sources"
        help={t("schemaDiscovery.kafkaBootstrapServersDescription")}
      >
        <TextInput
          label={t("schemaDiscovery.kafkaBootstrapServers")}
          {...text("bootstrapServers")}
          placeholder={t("schemaDiscovery.kafkaBootstrapServersPlaceholder")}
          data-testid="discover-kafka-bootstrap-servers"
        />
      </FormField>
    </>
  );
}

export function SchemaDiscovery({
  sourceId,
  sourceType,
  definition,
  setDefinition,
  required,
  columns,
  setColumns,
  roleIds,
  irTypes,
}: SchemaDiscoveryProps) {
  const { t } = useTranslation();
  // REQ-2367: one page of the columns is drawn; an edit names a column by its place among all.
  const page = useListPage(columns, "schema-discovery");
  // REQ-2361: each column read is offered with the alias the naming authority suggests.
  const suggestColumnAliases = useSuggestColumnAliases();
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const readsPath = READS_PATHS.has(sourceType);
  const always = rowColumns(sourceType, definition).filter((c) => c.name !== "");

  const handleDiscover = async () => {
    setLoading(true);
    setError(null);
    try {
      const read = (
        await discoverSourceSchema(sourceId, discoveryHints(sourceType, definition))
      ).columns.filter(
        // A sample's time and value are in every row, the value under the name given here.
        (c) => sourceType !== "prometheus" || (c.name !== "timestamp" && c.name !== "value"),
      );
      const offered = await previewedColumns(
        read.map((c) => ({
          name: c.name,
          dataType: toIrType(c.type),
          // A field read from the place of its own name needs none.
          path: readsPath && c.source_path !== c.name ? c.source_path || null : null,
        })),
        roleIds,
        suggestColumnAliases,
      );
      setColumns(offered.map((c, i) => ({ ...c, description: read[i].description })));
      page.showRow(0);
      if (read.length === 0 && always.length === 0) {
        setError(t("schemaDiscovery.noColumnsDiscovered"));
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  };

  const toggleAll = (checked: boolean) => {
    setColumns(columns.map((c) => ({ ...c, selected: checked })));
  };

  const updateColumn = (idx: number, patch: Partial<ColumnForm>) => {
    setColumns(columns.map((c, i) => (i === idx ? { ...c, ...patch } : c)));
  };

  const addManualColumn = () => {
    setColumns([...columns, blankColumn("", "text", roleIds)]);
    page.showRow(columns.length);
  };

  const removeColumn = (idx: number) => {
    setColumns(columns.filter((_, i) => i !== idx));
  };

  const selectedCount = columns.filter((c) => c.selected).length;
  const allSelected = columns.length > 0 && selectedCount === columns.length;
  const irTypeOptions = irTypes.map((it) => ({ value: it, label: it }));
  const fields = { sourceType, definition, setDefinition, required };

  return (
    <>
      {MAPPING_TYPES.has(sourceType) ? (
        <TableMappingBuilder {...fields} />
      ) : (
        <NamedTableFields {...fields} />
      )}
      <FormField size="full">
        <Stack gap="xs" data-testid="schema-discovery">
          <Text fw={600} fz="sm">
            {t("registerTableForm.columnsLabel")}
          </Text>
          {always.length > 0 && (
            <Text size="sm" c="dimmed" data-testid="defined-row-columns">
              {t("schemaDiscovery.rowColumns", { columns: always.map((c) => c.name).join(", ") })}
            </Text>
          )}
          <Group gap="xs">
            {DISCOVERABLE_TYPES.has(sourceType) && (
              <Button
                data-changes="false"
                variant="default"
                onClick={() => void handleDiscover()}
                loading={loading}
                data-testid="discover-schema-btn"
              >
                {t("schemaDiscovery.readColumns")}
              </Button>
            )}
            <Button variant="light" onClick={addManualColumn} data-testid="add-column-btn">
              {t("schemaDiscovery.addColumn")}
            </Button>
          </Group>
          {error && (
            <Alert color="red" data-testid="schema-discovery-error">
              {error}
            </Alert>
          )}
          {columns.length > 0 && (
            <>
              {/* The header's box selects every column, not the page's: past one page, say so. */}
              {page.state.pageCount > 1 && (
                <Text size="sm" c="dimmed" data-testid="discover-selected-count">
                  {t("schemaDiscovery.selectedOfAll", {
                    selected: selectedCount,
                    total: columns.length,
                  })}
                </Text>
              )}
              <Table.ScrollContainer minWidth={720}>
                <Table withTableBorder verticalSpacing="xs">
                  <Table.Thead>
                    <Table.Tr>
                      <Table.Th>
                        <Checkbox
                          checked={allSelected}
                          indeterminate={!allSelected && selectedCount > 0}
                          onChange={(e) => toggleAll(e.currentTarget.checked)}
                          aria-label={t("schemaDiscovery.selectAllColumns")}
                        />
                      </Table.Th>
                      <Table.Th>{t("schemaDiscovery.colName")}</Table.Th>
                      <Table.Th>{t("schemaDiscovery.colType")}</Table.Th>
                      <Table.Th>{t("schemaDiscovery.colAlias")}</Table.Th>
                      <Table.Th>{t("schemaDiscovery.colDescription")}</Table.Th>
                      {readsPath && <Table.Th>{t("schemaDiscovery.colSourcePath")}</Table.Th>}
                      <Table.Th ta="center">{t("schemaDiscovery.colHeaderPk")}</Table.Th>
                      <Table.Th>
                        <Text span visibleFrom="xs" fz="sm" fw={600}>
                          {t("schemaDiscovery.colActions")}
                        </Text>
                      </Table.Th>
                    </Table.Tr>
                  </Table.Thead>
                  <Table.Tbody>
                    {page.rows
                      .map((col, at) => ({ col, idx: page.first + at }))
                      .map(({ col, idx }) => (
                        <Table.Tr key={idx} opacity={col.selected ? 1 : 0.5}>
                          <Table.Td>
                            <Checkbox
                              checked={col.selected}
                              onChange={(e) =>
                                updateColumn(idx, { selected: e.currentTarget.checked })
                              }
                              aria-label={t("schemaDiscovery.selectColumn", {
                                name: col.name || idx + 1,
                              })}
                            />
                          </Table.Td>
                          <Table.Td>
                            <TextInput
                              aria-label={t("schemaDiscovery.colName")}
                              value={col.name}
                              onChange={(e) => updateColumn(idx, { name: e.currentTarget.value })}
                              placeholder={t("schemaDiscovery.namePlaceholder")}
                              w="8rem"
                            />
                          </Table.Td>
                          <Table.Td>
                            <Select
                              aria-label={t("schemaDiscovery.colType")}
                              data={irTypeOptions}
                              value={col.dataType}
                              onChange={(v) => v && updateColumn(idx, { dataType: v })}
                              allowDeselect={false}
                              w="9rem"
                            />
                          </Table.Td>
                          <Table.Td>
                            <TextInput
                              aria-label={t("schemaDiscovery.colAlias")}
                              value={col.alias}
                              onChange={(e) => updateColumn(idx, { alias: e.currentTarget.value })}
                              placeholder={t("schemaDiscovery.aliasOptional")}
                              w="7rem"
                            />
                          </Table.Td>
                          <Table.Td>
                            <TextInput
                              aria-label={t("schemaDiscovery.colDescription")}
                              value={col.description}
                              onChange={(e) =>
                                updateColumn(idx, { description: e.currentTarget.value })
                              }
                              placeholder={t("schemaDiscovery.descriptionOptional")}
                              w="10rem"
                            />
                          </Table.Td>
                          {readsPath && (
                            <Table.Td>
                              <TextInput
                                aria-label={t("schemaDiscovery.colSourcePath")}
                                value={col.path ?? ""}
                                onChange={(e) => updateColumn(idx, { path: e.currentTarget.value })}
                                placeholder={col.name}
                                w="10rem"
                              />
                            </Table.Td>
                          )}
                          <Table.Td ta="center">
                            <Tip text={t("schemaDiscovery.primaryKeyTitle")}>
                              <Checkbox
                                checked={col.isPrimaryKey}
                                onChange={(e) =>
                                  updateColumn(idx, { isPrimaryKey: e.currentTarget.checked })
                                }
                                aria-label={t("schemaDiscovery.primaryKeyAriaLabel", {
                                  name: col.name || idx + 1,
                                })}
                                data-testid={`discover-col-pk-${col.name || idx}`}
                              />
                            </Tip>
                          </Table.Td>
                          <Table.Td>
                            <ActionIcon
                              variant="subtle"
                              color="red"
                              aria-label={t("schemaDiscovery.removeColumn", {
                                name: col.name || idx + 1,
                              })}
                              onClick={() => removeColumn(idx)}
                            >
                              <Trash2 size={14} />
                            </ActionIcon>
                          </Table.Td>
                        </Table.Tr>
                      ))}
                  </Table.Tbody>
                </Table>
              </Table.ScrollContainer>
              <ListPager state={page.state} />
            </>
          )}
        </Stack>
      </FormField>
    </>
  );
}
