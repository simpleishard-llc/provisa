// Copyright (c) 2026 Kenneth Stott
// Canary: 7e5a0c93-1d48-4b2f-a6e7-c9b30f8d4a12
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  Alert,
  Badge,
  Button,
  Code,
  Group,
  Stack,
  Switch,
  Table,
  Text,
  TextInput,
} from "@mantine/core";
import { Plus, X } from "lucide-react";
import {
  createEdgeType,
  declareEdges,
  fetchEdgeDeclarations,
  fetchEdgeTypes,
  removeEdgeType,
  withdrawEdges,
  type DeclarableTable,
  type EdgeDeclaration,
  type EdgeType,
} from "../../api/entityGraph";
import { fetchEntities, type EntityScan } from "../../api/entities";
import { Select } from "../../components/Select";
import {
  FormChecks,
  FormField,
  FormFooter,
  FormIdentifiers,
  FormLayout,
} from "../../components/form/FormLayout";
import { useRequiredFields } from "../../components/form/useRequiredFields";
import { ListRow } from "../../components/list/ListTable";
import { PanelSection } from "../../components/list/PanelBody";
import { SortGroupTable } from "../../components/list/SortGroupTable";

/**
 * REQ-2281 (amended 2026-11-30): the entity graph on the Entities page. The closed list of
 * relationship types (each a from and to entity, an inverse name, hierarchical and transitive),
 * kept in the Entities domain: + Type for its stewards. The declarations that tables state edges
 * (one type, or a kind column's values mapped to types or their inverses): + Declaration for a
 * steward of a table's domain, or a request to them. A declaration in a domain the reader cannot
 * reach is counted, never shown.
 */
export function EntityGraphSection() {
  const { t } = useTranslation();
  const [types, setTypes] = useState<{
    can_create: boolean;
    types: EdgeType[];
    scan: EntityScan;
  } | null>(null);
  const [declared, setDeclared] = useState<{
    declarations: EdgeDeclaration[];
    hidden_count: number;
    tables: DeclarableTable[];
  } | null>(null);
  const [form, setForm] = useState<"type" | "declaration" | null>(null);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");

  const load = () =>
    Promise.all([fetchEdgeTypes(), fetchEdgeDeclarations()])
      .then(([ty, de]) => {
        setTypes(ty);
        setDeclared(de);
      })
      .catch((e) => setError(String(e)));
  useEffect(() => {
    void load();
  }, []);

  const act = async (run: () => Promise<unknown>) => {
    setError("");
    try {
      await run();
      await load();
    } catch (e) {
      setError(String(e));
    }
  };

  if (types === null || declared === null) return error ? <Alert color="red">{error}</Alert> : null;

  return (
    <Stack gap="md" data-testid="entity-graph">
      {error && <Alert color="red">{error}</Alert>}
      {message && <Alert color="green">{message}</Alert>}
      <PanelSection
        title={t("entityGraph.typesTitle")}
        description={t("entityGraph.typesIntro")}
        data-testid="entity-graph-types"
      >
        {types.can_create && (
          <Group>
            <Button
              variant={form === "type" ? "outline" : "light"}
              leftSection={form === "type" ? <X size={14} /> : <Plus size={14} />}
              data-testid="entity-graph-type-add"
              onClick={() => setForm(form === "type" ? null : "type")}
            >
              {form === "type" ? t("entityGraph.closeForm") : t("entityGraph.addType")}
            </Button>
          </Group>
        )}
        {form === "type" && (
          <TypeForm
            onCancel={() => setForm(null)}
            onCreated={async (name) => {
              setForm(null);
              setMessage(t("entityGraph.typeCreated", { name }));
              await load();
            }}
          />
        )}
        <SortGroupTable
          testPrefix="entity-graph-types"
          testId="entity-graph-types-table"
          rows={types.types}
          columns={[
            { key: "name", label: t("entityGraph.columnName"), sortValue: (r) => r.name },
            {
              key: "ends",
              label: t("entityGraph.columnEnds"),
              sortValue: (r) => `${r.from_entity} ${r.to_entity}`,
            },
            {
              key: "inverse",
              label: t("entityGraph.columnInverse"),
              sortValue: (r) => r.inverse_name,
            },
            {
              key: "shape",
              label: t("entityGraph.columnShape"),
              sortValue: (r) => Number(r.hierarchical) * 2 + Number(r.transitive),
            },
          ]}
          headers={[{ col: "name" }, { col: "ends" }, { col: "inverse" }, { col: "shape" }]}
          colSpan={4}
          rowKey={(r) => r.name}
          empty={t("entityGraph.typesEmpty")}
          emptyTestId="entity-graph-types-empty"
          render={(r) => (
            <ListRow key={r.name} testId={`entity-graph-type-${r.name}`}>
              <Table.Td>
                <Group gap="xs" wrap="nowrap">
                  <Code>{r.name}</Code>
                  {types.can_create && (
                    <Button
                      variant="subtle"
                      size="compact-xs"
                      aria-label={t("entityGraph.removeType", { name: r.name })}
                      data-testid={`entity-graph-type-remove-${r.name}`}
                      onClick={() => act(() => removeEdgeType(r.name))}
                    >
                      <X size={12} />
                    </Button>
                  )}
                </Group>
              </Table.Td>
              <Table.Td>
                <Text fz="sm">
                  {r.from_entity} → {r.to_entity}
                </Text>
              </Table.Td>
              <Table.Td>
                <Code>{r.inverse_name}</Code>
              </Table.Td>
              <Table.Td>
                <Group gap={4}>
                  {r.hierarchical && <Badge variant="light">{t("entityGraph.hierarchical")}</Badge>}
                  {r.transitive && <Badge variant="light">{t("entityGraph.transitive")}</Badge>}
                </Group>
              </Table.Td>
            </ListRow>
          )}
        />
        {types.scan.error && (
          <Alert color="red" data-testid="entity-graph-scan-error">
            {types.scan.error}
          </Alert>
        )}
      </PanelSection>
      <PanelSection
        title={t("entityGraph.declarationsTitle")}
        description={t("entityGraph.declarationsIntro")}
        data-testid="entity-graph-declarations"
      >
        {declared.tables.length > 0 && types.types.length > 0 && (
          <Group>
            <Button
              variant={form === "declaration" ? "outline" : "light"}
              leftSection={form === "declaration" ? <X size={14} /> : <Plus size={14} />}
              data-testid="entity-graph-declaration-add"
              onClick={() => setForm(form === "declaration" ? null : "declaration")}
            >
              {form === "declaration"
                ? t("entityGraph.closeForm")
                : t("entityGraph.addDeclaration")}
            </Button>
          </Group>
        )}
        {form === "declaration" && (
          <DeclarationForm
            tables={declared.tables}
            types={types.types}
            onCancel={() => setForm(null)}
            onDone={async (requested) => {
              setForm(null);
              setMessage(
                requested === undefined
                  ? t("entityGraph.declared")
                  : t("entityGraph.requested", { id: requested }),
              );
              await load();
            }}
          />
        )}
        <SortGroupTable
          testPrefix="entity-graph-declarations"
          testId="entity-graph-declarations-table"
          rows={declared.declarations}
          columns={[
            {
              key: "table",
              label: t("entityGraph.columnTable"),
              sortValue: (d) => `${d.domain_id}.${d.table_name}`,
            },
            {
              key: "columns",
              label: t("entityGraph.columnColumns"),
              sortValue: (d) => `${d.from_column} ${d.to_column}`,
            },
            {
              key: "typing",
              label: t("entityGraph.columnTyping"),
              sortValue: (d) => d.edge_type ?? d.kind_column ?? "",
            },
          ]}
          headers={[{ col: "table" }, { col: "columns" }, { col: "typing" }]}
          colSpan={3}
          rowKey={(d) => d.id}
          empty={t("entityGraph.declarationsEmpty")}
          emptyTestId="entity-graph-declarations-empty"
          render={(d) => (
            <ListRow key={d.id} testId={`entity-graph-declaration-${d.id}`}>
              <Table.Td>
                <Group gap="xs" wrap="nowrap">
                  <Text fz="sm">
                    {d.domain_id}.{d.table_name}
                  </Text>
                  {d.can_withdraw && (
                    <Button
                      variant="subtle"
                      size="compact-xs"
                      aria-label={t("entityGraph.withdraw", { table: d.table_name })}
                      data-testid={`entity-graph-declaration-withdraw-${d.id}`}
                      onClick={() => act(() => withdrawEdges(d.id))}
                    >
                      <X size={12} />
                    </Button>
                  )}
                </Group>
              </Table.Td>
              <Table.Td>
                <Text fz="sm">
                  {d.from_column} → {d.to_column}
                </Text>
              </Table.Td>
              <Table.Td>
                {d.edge_type !== null ? (
                  <Code>{d.edge_type}</Code>
                ) : (
                  <Stack gap={2}>
                    <Text fz="xs" c="dimmed">
                      {t("entityGraph.byKind", { column: d.kind_column })}
                    </Text>
                    {Object.entries(d.kind_map ?? {}).map(([value, type]) => (
                      <Text fz="xs" key={value}>
                        <Code>{value}</Code> → <Code>{type}</Code>
                      </Text>
                    ))}
                  </Stack>
                )}
              </Table.Td>
            </ListRow>
          )}
        />
        {declared.hidden_count > 0 && (
          <Text fz="xs" c="dimmed">
            {t("entityGraph.hiddenDeclarations", { count: declared.hidden_count })}
          </Text>
        )}
      </PanelSection>
    </Stack>
  );
}

function TypeForm({
  onCancel,
  onCreated,
}: {
  onCancel: () => void;
  onCreated: (name: string) => Promise<void>;
}) {
  const { t } = useTranslation();
  const [entities, setEntities] = useState<string[]>([]);
  const [name, setName] = useState("");
  const [inverse, setInverse] = useState("");
  const [fromEntity, setFromEntity] = useState<string | null>(null);
  const [toEntity, setToEntity] = useState<string | null>(null);
  const [hierarchical, setHierarchical] = useState(false);
  const [transitive, setTransitive] = useState(false);
  const [saving, setSaving] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const required = useRequiredFields({
    name,
    inverse,
    from: fromEntity ?? "",
    to: toEntity ?? "",
  });

  useEffect(() => {
    fetchEntities()
      .then((r) => setEntities(r.entities.map((e) => e.name)))
      .catch((e) => setProblem(String(e)));
  }, []);

  const save = async () => {
    if (!required.validate() || fromEntity === null || toEntity === null) return;
    setSaving(true);
    setProblem(null);
    try {
      const made = await createEdgeType({
        name: name.trim(),
        inverse_name: inverse.trim(),
        from_entity: fromEntity,
        to_entity: toEntity,
        hierarchical,
        transitive,
        description: null,
      });
      await onCreated(made.name);
    } catch (e) {
      setProblem(String(e));
    } finally {
      setSaving(false);
    }
  };
  const options = entities.map((e) => ({ value: e, label: e }));

  return (
    <FormLayout data-testid="entity-graph-type-form">
      <FormIdentifiers>
        <FormField size="medium" hint={t("entityGraph.nameHelp")}>
          <TextInput
            label={t("entityGraph.nameLabel")}
            value={name}
            onChange={(e) => setName(e.currentTarget.value)}
            data-testid="entity-graph-type-name"
            {...required.field("name")}
          />
        </FormField>
        <FormField size="medium" hint={t("entityGraph.inverseHelp")}>
          <TextInput
            label={t("entityGraph.inverseLabel")}
            value={inverse}
            onChange={(e) => setInverse(e.currentTarget.value)}
            data-testid="entity-graph-type-inverse"
            {...required.field("inverse")}
          />
        </FormField>
      </FormIdentifiers>
      <FormField size="medium" hint={t("entityGraph.fromHelp")}>
        <Select
          label={t("entityGraph.fromLabel")}
          data={options}
          value={fromEntity}
          onChange={setFromEntity}
          data-testid="entity-graph-type-from"
          {...required.field("from")}
        />
      </FormField>
      <FormField size="medium" hint={t("entityGraph.toHelp")}>
        <Select
          label={t("entityGraph.toLabel")}
          data={options}
          value={toEntity}
          onChange={setToEntity}
          data-testid="entity-graph-type-to"
          {...required.field("to")}
        />
      </FormField>
      <FormChecks>
        <FormField size="medium" docs="ontology/" help={t("entityGraph.hierarchicalHelp")}>
          <Switch
            label={t("entityGraph.hierarchical")}
            checked={hierarchical}
            onChange={(e) => setHierarchical(e.currentTarget.checked)}
            data-testid="entity-graph-type-hierarchical"
          />
        </FormField>
        <FormField size="medium" docs="ontology/" help={t("entityGraph.transitiveHelp")}>
          <Switch
            label={t("entityGraph.transitive")}
            checked={transitive}
            onChange={(e) => setTransitive(e.currentTarget.checked)}
            data-testid="entity-graph-type-transitive"
          />
        </FormField>
      </FormChecks>
      <FormFooter
        panel
        onSave={save}
        saving={saving}
        onCancel={onCancel}
        problem={problem ?? undefined}
        saveProps={{ "data-testid": "entity-graph-type-submit" }}
      />
    </FormLayout>
  );
}

/** One kind value and the type (or inverse name) it maps to. */
interface KindRow {
  value: string;
  type: string | null;
}

function DeclarationForm({
  tables,
  types,
  onCancel,
  onDone,
}: {
  tables: DeclarableTable[];
  types: EdgeType[];
  onCancel: () => void;
  onDone: (requested: number | undefined) => Promise<void>;
}) {
  const { t } = useTranslation();
  const [tableId, setTableId] = useState<string | null>(null);
  const [fromColumn, setFromColumn] = useState<string | null>(null);
  const [toColumn, setToColumn] = useState<string | null>(null);
  const [typing, setTyping] = useState<"type" | "kind">("type");
  const [edgeType, setEdgeType] = useState<string | null>(null);
  const [kindColumn, setKindColumn] = useState<string | null>(null);
  const [kinds, setKinds] = useState<KindRow[]>([{ value: "", type: null }]);
  const [saving, setSaving] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const required = useRequiredFields({
    table: tableId ?? "",
    from: fromColumn ?? "",
    to: toColumn ?? "",
    typing: typing === "type" ? (edgeType ?? "") : (kindColumn ?? ""),
  });

  const table = tables.find((x) => String(x.id) === tableId) ?? null;
  const columns = (table?.columns ?? []).map((c) => ({
    value: c.name,
    label: c.data_type ? `${c.name} (${c.data_type})` : c.name,
  }));
  const typeNames = types.flatMap((x) => [
    { value: x.name, label: x.name },
    {
      value: x.inverse_name,
      label: `${x.inverse_name} (${t("entityGraph.inverseOf", { name: x.name })})`,
    },
  ]);

  const save = async () => {
    if (!required.validate() || table === null || fromColumn === null || toColumn === null) return;
    setSaving(true);
    setProblem(null);
    try {
      const kindMap = Object.fromEntries(
        kinds
          .filter((k) => k.value.trim() !== "" && k.type !== null)
          .map((k) => [k.value.trim(), k.type as string]),
      );
      const made = await declareEdges({
        table_id: table.id,
        from_column: fromColumn,
        to_column: toColumn,
        edge_type: typing === "type" ? edgeType : null,
        kind_column: typing === "kind" ? kindColumn : null,
        kind_map: typing === "kind" ? kindMap : null,
      });
      await onDone(made.requested);
    } catch (e) {
      setProblem(String(e));
    } finally {
      setSaving(false);
    }
  };

  return (
    <FormLayout data-testid="entity-graph-declaration-form">
      <FormIdentifiers>
        <FormField hint={t("entityGraph.tableHelp")} size="long">
          <Select
            label={t("entityGraph.tableLabel")}
            searchable
            data={tables.map((x) => ({
              value: String(x.id),
              label: `${x.domain_id}.${x.table_name}`,
            }))}
            value={tableId}
            onChange={(v) => {
              setTableId(v);
              setFromColumn(null);
              setToColumn(null);
              setKindColumn(null);
            }}
            data-testid="entity-graph-declaration-table"
            {...required.field("table")}
          />
        </FormField>
      </FormIdentifiers>
      <FormField size="medium" hint={t("entityGraph.fromColumnHelp")}>
        <Select
          label={t("entityGraph.fromColumnLabel")}
          data={columns}
          value={fromColumn}
          onChange={setFromColumn}
          data-testid="entity-graph-declaration-from"
          {...required.field("from")}
        />
      </FormField>
      <FormField size="medium" hint={t("entityGraph.toColumnHelp")}>
        <Select
          label={t("entityGraph.toColumnLabel")}
          data={columns}
          value={toColumn}
          onChange={setToColumn}
          data-testid="entity-graph-declaration-to"
          {...required.field("to")}
        />
      </FormField>
      <FormField size="medium" hint={t("entityGraph.typingHelp")}>
        <Select
          label={t("entityGraph.typingLabel")}
          data={[
            { value: "type", label: t("entityGraph.typingType") },
            { value: "kind", label: t("entityGraph.typingKind") },
          ]}
          value={typing}
          onChange={(v) => setTyping(v === "kind" ? "kind" : "type")}
          allowDeselect={false}
          data-testid="entity-graph-declaration-typing"
        />
      </FormField>
      {typing === "type" ? (
        <FormField size="medium" hint={t("entityGraph.typeHelp")}>
          <Select
            label={t("entityGraph.typeLabel")}
            data={typeNames}
            value={edgeType}
            onChange={setEdgeType}
            data-testid="entity-graph-declaration-type"
            {...required.field("typing")}
          />
        </FormField>
      ) : (
        <>
          <FormField size="medium" hint={t("entityGraph.kindColumnHelp")}>
            <Select
              label={t("entityGraph.kindColumnLabel")}
              data={columns}
              value={kindColumn}
              onChange={setKindColumn}
              data-testid="entity-graph-declaration-kind"
              {...required.field("typing")}
            />
          </FormField>
          <FormField hint={t("entityGraph.kindMapHelp")} size="long">
            <Stack gap="xs" data-testid="entity-graph-declaration-kinds">
              {kinds.map((k, i) => (
                <Group key={i} gap="xs" wrap="nowrap" align="end">
                  <TextInput
                    label={t("entityGraph.kindValueLabel")}
                    value={k.value}
                    onChange={(e) => {
                      const value = e.currentTarget.value;
                      setKinds((rows) => rows.map((r, j) => (j === i ? { ...r, value } : r)));
                    }}
                    data-testid={`entity-graph-kind-value-${i}`}
                  />
                  <Select
                    label={t("entityGraph.typeLabel")}
                    data={typeNames}
                    value={k.type}
                    onChange={(type) =>
                      setKinds((rows) => rows.map((r, j) => (j === i ? { ...r, type } : r)))
                    }
                    data-testid={`entity-graph-kind-type-${i}`}
                  />
                </Group>
              ))}
              <Group>
                <Button
                  variant="subtle"
                  size="compact-sm"
                  leftSection={<Plus size={12} />}
                  data-testid="entity-graph-kind-add"
                  onClick={() => setKinds((rows) => [...rows, { value: "", type: null }])}
                >
                  {t("entityGraph.addKind")}
                </Button>
              </Group>
            </Stack>
          </FormField>
        </>
      )}
      <FormFooter
        panel
        onSave={save}
        saving={saving}
        onCancel={onCancel}
        problem={problem ?? undefined}
        saveProps={{ "data-testid": "entity-graph-declaration-submit" }}
      />
    </FormLayout>
  );
}
