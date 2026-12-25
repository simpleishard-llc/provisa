// Copyright (c) 2026 Kenneth Stott
// Canary: a03f3a03-b6a1-4788-99c9-ce711ccd8264
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { FormField, FormFooter, FormLayout } from "./form/FormLayout";
import {
  ActionIcon,
  Alert,
  Button,
  Card,
  Checkbox,
  Group,
  Table,
  Text,
  TextInput,
  Title,
} from "@mantine/core";
import { Select } from "./Select";
import { Trash2 } from "lucide-react";
import { discoverSourceSchema, fetchIrTypes } from "../api/admin";
import type { DiscoveredColumn } from "../api/admin";
import { useRegisterTable, useRoles } from "../hooks/useAdminQueries";
import { IR_TYPES_FALLBACK, toIrType } from "../irTypes";
import { refusedColumnOf } from "../pages/tables/helpers";
import { refusalError } from "../i18n/serverMessage";
import { Tip } from "./Tip";
import { ListPager } from "./list/ListTable";
import { useListPage } from "./list/useListSortGroup";

interface ColumnRow {
  selected: boolean;
  name: string;
  type: string;
  alias: string;
  description: string;
  sourcePath: string;
  isPrimaryKey: boolean;
}

interface SchemaDiscoveryProps {
  sourceId: string;
  sourceType: string;
  onClose: () => void;
  onRegistered?: () => void;
}

function toColumnRows(cols: DiscoveredColumn[]): ColumnRow[] {
  return cols.map((c) => ({
    selected: true,
    name: c.name,
    type: toIrType(c.type),
    alias: "",
    description: c.description,
    sourcePath: c.source_path,
    isPrimaryKey: false,
  }));
}

/** Hint fields vary by source type. */
function DiscoverHints({
  sourceType,
  hints,
  setHints,
}: {
  sourceType: string;
  hints: Record<string, string>;
  setHints: (h: Record<string, string>) => void;
}) {
  const { t } = useTranslation();
  if (sourceType === "mongodb") {
    return (
      <FormField size="medium">
        <TextInput
          label={t("schemaDiscovery.collection")}
          value={hints.collection ?? ""}
          onChange={(e) => setHints({ ...hints, collection: e.currentTarget.value })}
          placeholder={t("schemaDiscovery.collectionPlaceholder")}
        />
      </FormField>
    );
  }
  if (sourceType === "elasticsearch") {
    return (
      <FormField size="medium">
        <TextInput
          label={t("schemaDiscovery.indexPattern")}
          value={hints.index ?? ""}
          onChange={(e) => setHints({ ...hints, index: e.currentTarget.value })}
          placeholder={t("schemaDiscovery.indexPatternPlaceholder")}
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
            value={hints.keyspace ?? ""}
            onChange={(e) => setHints({ ...hints, keyspace: e.currentTarget.value })}
            placeholder={t("schemaDiscovery.keyspacePlaceholder")}
          />
        </FormField>
        <FormField size="medium">
          <TextInput
            label={t("schemaDiscovery.table")}
            value={hints.table ?? ""}
            onChange={(e) => setHints({ ...hints, table: e.currentTarget.value })}
            placeholder={t("schemaDiscovery.tablePlaceholder")}
          />
        </FormField>
      </>
    );
  }
  if (sourceType === "prometheus") {
    return (
      <FormField size="medium">
        <TextInput
          label={t("schemaDiscovery.metricName")}
          value={hints.metric ?? ""}
          onChange={(e) => setHints({ ...hints, metric: e.currentTarget.value })}
          placeholder={t("schemaDiscovery.metricNamePlaceholder")}
        />
      </FormField>
    );
  }
  if (sourceType === "kafka") {
    // REQ-1767/REQ-150: topic is required (subject naming convention "<topic>-value" in Schema
    // Registry); schemaRegistryUrl is optional — falls back to the source's own
    // federation_hints.schema_registry_url (discovery_schema.py's kafka branch) when unset.
    // Leaving BOTH schemaRegistryUrl and the source's stored registry URL unset naturally falls
    // through to SchemaSource.SAMPLE server-side: discovery consumes real messages off the live
    // topic and infers column types from their shape instead of querying a registry. No
    // registry-vs-sample toggle needed — the empty registry-url field itself is the switch.
    // bootstrapServers is an optional override for that sample path (else the source's own
    // host:port), surfaced here so sample mode is reachable without a stored/registered source.
    return (
      <>
        <FormField size="medium">
          <TextInput
            label={t("schemaDiscovery.kafkaTopic")}
            value={hints.topic ?? ""}
            onChange={(e) => setHints({ ...hints, topic: e.currentTarget.value })}
            placeholder={t("schemaDiscovery.kafkaTopicPlaceholder")}
            data-testid="discover-kafka-topic"
          />
        </FormField>
        <FormField size="long" hint={t("schemaDiscovery.kafkaSchemaRegistryUrlDescription")}>
          <TextInput
            label={t("schemaDiscovery.kafkaSchemaRegistryUrl")}
            value={hints.schema_registry_url ?? ""}
            onChange={(e) => setHints({ ...hints, schema_registry_url: e.currentTarget.value })}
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
            value={hints.bootstrap_servers ?? ""}
            onChange={(e) => setHints({ ...hints, bootstrap_servers: e.currentTarget.value })}
            placeholder={t("schemaDiscovery.kafkaBootstrapServersPlaceholder")}
            data-testid="discover-kafka-bootstrap-servers"
          />
        </FormField>
      </>
    );
  }
  return null;
}

export function SchemaDiscovery({
  sourceId,
  sourceType,
  onClose,
  onRegistered,
}: SchemaDiscoveryProps) {
  const { t } = useTranslation();
  const [columns, setColumns] = useState<ColumnRow[]>([]);
  // REQ-2367: one page of the columns is drawn; an edit names a column by its place among all.
  const [refusedColumn, setRefusedColumn] = useState<{ column: string } | null>(null);
  const page = useListPage(columns, "schema-discovery", {
    open: refusedColumn && {
      key: refusedColumn,
      index: columns.findIndex((c) => (c.alias || c.name) === refusedColumn.column),
    },
  });
  // REQ-1767: the full current role-id list, matching RegisterTableForm's own working
  // convention (its column checkboxes default to ALL roles) — NOT `["*"]` (stage2.py's V003
  // authorization gate treats only `visible_to === null` as unrestricted, never a literal "*"
  // entry, so a column granted only to "*" is visible to no real role, ever) and NOT `[]` either
  // (schema_gen.py's own compile-time filter treats an empty list as unrestricted, but that's
  // inconsistent with stage2.py's stricter null-only check — matching the real role list sidesteps
  // the inconsistency entirely rather than depending on either file's specific empty/null handling).
  const { roles } = useRoles();
  // IR type vocabulary for the per-column type dropdown (REQ-846), from the backend.
  const [irTypes, setIrTypes] = useState<string[]>(IR_TYPES_FALLBACK);
  useEffect(() => {
    fetchIrTypes()
      .then((t) => {
        if (t.length > 0) setIrTypes(t);
      })
      .catch(() => setIrTypes(IR_TYPES_FALLBACK));
  }, []);
  const [hints, setHints] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [regForm, setRegForm] = useState({
    domainId: "",
    schemaName: "default",
    tableName: "",
  });
  const [registering, setRegistering] = useState(false);
  const { registerTable } = useRegisterTable();

  const handleDiscover = async () => {
    setLoading(true);
    setError(null);
    try {
      const resp = await discoverSourceSchema(sourceId, hints);
      setColumns(toColumnRows(resp.columns));
      page.showRow(0);
      if (resp.columns.length === 0) {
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

  const updateColumn = (idx: number, patch: Partial<ColumnRow>) => {
    setColumns(columns.map((c, i) => (i === idx ? { ...c, ...patch } : c)));
  };

  const addManualColumn = () => {
    setColumns([
      ...columns,
      {
        selected: true,
        name: "",
        type: "text",
        alias: "",
        description: "",
        sourcePath: "",
        isPrimaryKey: false,
      },
    ]);
    page.showRow(columns.length);
  };

  const removeColumn = (idx: number) => {
    setColumns(columns.filter((_, i) => i !== idx));
  };

  const handleRegister = async () => {
    const selected = columns.filter((c) => c.selected && c.name.trim());
    if (selected.length === 0) {
      setError(t("schemaDiscovery.selectColumnRequired"));
      return;
    }
    if (!regForm.domainId.trim() || !regForm.tableName.trim()) {
      setError(t("schemaDiscovery.domainTableRequired"));
      return;
    }
    setRegistering(true);
    setError(null);
    try {
      const result = await registerTable({
        sourceId,
        domainId: regForm.domainId,
        schemaName: regForm.schemaName,
        tableName: regForm.tableName,
        columns: selected.map((c) => ({
          name: c.alias || c.name,
          // REQ-1767: was `["*"]` — schema_gen.py's compile-time filter treats a NON-EMPTY
          // visible_to as an explicit role-id allowlist; "*" is not a real role id, so no role
          // ever matched at compile time and the table was silently excluded from every
          // compiled GraphQL/SQL/Cypher schema, for every role, permanently (row existed in the
          // DB, invisible everywhere). An empty list `[]` fixes compilation (schema_gen.py
          // treats falsy visible_to as unrestricted) but NOT query-time authorization —
          // stage2.py's V003 gate checks `visible_to is None` specifically, so `[]` still reads
          // as "granted to nobody" there ("[V003] Column ... is not visible to this role" at
          // query time, live-traced). The real role-id list satisfies BOTH checks unambiguously,
          // matching RegisterTableForm's own already-working convention (its column checkboxes
          // default to every role) — this bug affected every type using this Discover flow
          // (mongodb/elasticsearch/cassandra/prometheus), not just kafka.
          visibleTo: roles.map((r) => r.id),
          alias: c.alias || undefined,
          description: c.description || undefined,
          // Persist the steward's assigned canonical IR type (REQ-846).
          dataType: c.type || undefined,
          // REQ-1769: without a declared PK, push_wiring.py's wire_push_listeners
          // refuses to start a CDC listener for kafka/websocket sources registered
          // through this flow — see source-to-query-streaming.spec.ts.
          isPrimaryKey: c.isPrimaryKey || undefined,
        })),
      });
      if (!result.success) {
        setRefusedColumn(refusedColumnOf(result));
        throw refusalError(result);
      }
      onRegistered?.();
      onClose();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setRegistering(false);
    }
  };

  const selectedCount = columns.filter((c) => c.selected).length;
  const allSelected = columns.length > 0 && selectedCount === columns.length;
  const irTypeOptions = irTypes.map((it) => ({ value: it, label: it }));

  return (
    <Card withBorder mt="md" data-testid="schema-discovery">
      <Group justify="space-between" align="center">
        <Title order={4} m={0}>
          {t("schemaDiscovery.title", { sourceId })}
        </Title>
        <Button variant="default" size="xs" onClick={onClose}>
          {t("schemaDiscovery.close")}
        </Button>
      </Group>

      {error && (
        <Alert color="red" mt="sm" data-testid="schema-discovery-error">
          {error}
        </Alert>
      )}

      <FormLayout style={{ marginTop: "0.75rem" }}>
        <DiscoverHints sourceType={sourceType} hints={hints} setHints={setHints} />
        <FormFooter
          action={
            <Button onClick={handleDiscover} loading={loading} data-testid="discover-schema-btn">
              {loading ? t("schemaDiscovery.discovering") : t("schemaDiscovery.discover")}
            </Button>
          }
        >
          <Button variant="light" onClick={addManualColumn} data-testid="add-column-btn">
            {t("schemaDiscovery.addColumn")}
          </Button>
        </FormFooter>
      </FormLayout>

      {columns.length > 0 && (
        <>
          {/* The header's box selects every column, not the page's: past one page, say so. */}
          {page.state.pageCount > 1 && (
            <Text size="sm" c="dimmed" mt="md" data-testid="discover-selected-count">
              {t("schemaDiscovery.selectedOfAll", {
                selected: selectedCount,
                total: columns.length,
              })}
            </Text>
          )}
          <Table.ScrollContainer minWidth={720} mt="md">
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
                  <Table.Th>{t("schemaDiscovery.colSourcePath")}</Table.Th>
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
                          onChange={(e) => updateColumn(idx, { selected: e.currentTarget.checked })}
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
                          value={col.type}
                          onChange={(v) => v && updateColumn(idx, { type: v })}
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
                      <Table.Td c="dimmed" fz="xs">
                        {col.sourcePath}
                      </Table.Td>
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

          <Title order={5} mt="md" mb="xs">
            {t("schemaDiscovery.registerTableHeading")}
          </Title>
          <FormLayout>
            <FormField size="medium">
              <TextInput
                label={t("schemaDiscovery.domainId")}
                required
                value={regForm.domainId}
                onChange={(e) => setRegForm({ ...regForm, domainId: e.currentTarget.value })}
                placeholder={t("schemaDiscovery.domainIdPlaceholder")}
              />
            </FormField>
            <FormField size="medium">
              <TextInput
                label={t("schemaDiscovery.schema")}
                value={regForm.schemaName}
                onChange={(e) => setRegForm({ ...regForm, schemaName: e.currentTarget.value })}
              />
            </FormField>
            <FormField size="medium">
              <TextInput
                label={t("schemaDiscovery.tableName")}
                required
                value={regForm.tableName}
                onChange={(e) => setRegForm({ ...regForm, tableName: e.currentTarget.value })}
                placeholder={t("schemaDiscovery.tableNamePlaceholder")}
              />
            </FormField>
            <FormFooter
              action={
                <Button
                  onClick={handleRegister}
                  loading={registering}
                  data-testid="register-table-btn"
                >
                  {registering ? t("schemaDiscovery.registering") : t("schemaDiscovery.register")}
                </Button>
              }
            />
          </FormLayout>
        </>
      )}
    </Card>
  );
}
