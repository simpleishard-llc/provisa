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
import type { TFunction } from "i18next";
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
  EDGE_TYPE_NAME,
  createEdgeType,
  fetchEdgeTypes,
  removeEdgeType,
  type EdgeType,
} from "../../api/entityGraph";
import { fetchEntities, type EntityScan } from "../../api/entities";
import { EntityLink } from "../../components/EntityLink";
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
 * REQ-2281 (amended 2026-12-01): the Entities page's Relationship types tab. The closed list of
 * entity edge types (each a from and to entity, an inverse name, hierarchical and transitive),
 * kept in the Entities domain: + Type for its stewards. REQ-2371 (amended 2026-12-02): a name and
 * its inverse are Cypher relationship types (PARENT_OF, CHILD_OF), one type read two ways. There is no edge declaration here: an
 * entity's edges follow from the kinds of registered relationships (REQ-2371), and each entity's
 * panel lists them.
 */
export function EntityTypesTab() {
  const { t } = useTranslation();
  const [types, setTypes] = useState<{
    can_create: boolean;
    types: EdgeType[];
    scan: EntityScan;
  } | null>(null);
  const [form, setForm] = useState<"type" | null>(null);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");

  const load = () =>
    fetchEdgeTypes()
      .then(setTypes)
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

  if (types === null) return error ? <Alert color="red">{error}</Alert> : null;

  return (
    <Stack gap="md" mt="md" data-testid="entity-graph">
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
            listed={types.types}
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
                  <EntityLink kind="entity" id={r.from_entity}>
                    {r.from_entity}
                  </EntityLink>
                  {" → "}
                  <EntityLink kind="entity" id={r.to_entity}>
                    {r.to_entity}
                  </EntityLink>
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
    </Stack>
  );
}

/** REQ-2371: why a name typed for a new type cannot join the list ``listed``, or undefined. */
function edgeTypeNameProblem(
  t: TFunction,
  value: string,
  listed: EdgeType[],
  other?: string,
): string | undefined {
  const name = value.trim();
  if (name === "") return undefined; // the required check names it
  if (!EDGE_TYPE_NAME.test(name)) return t("entityGraph.nameFormat");
  if (other !== undefined && name === other.trim()) return t("entityGraph.inverseSame");
  const holder = listed.find((x) => x.name === name || x.inverse_name === name);
  if (holder) return t("entityGraph.nameTaken", { name, type: holder.name });
  return undefined;
}

function TypeForm({
  listed,
  onCancel,
  onCreated,
}: {
  listed: EdgeType[];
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
  // Shown once a name field is left or the form saved, as the required marker is.
  const [checked, setChecked] = useState<ReadonlySet<"name" | "inverse">>(new Set());
  const problems = {
    name: edgeTypeNameProblem(t, name, listed),
    inverse: edgeTypeNameProblem(t, inverse, listed, name),
  };
  const nameField = (key: "name" | "inverse") => {
    const base = required.field(key);
    return {
      ...base,
      error: base.error ?? (checked.has(key) ? problems[key] : undefined),
      onBlur: () => {
        base.onBlur();
        setChecked((prev) => new Set([...prev, key]));
      },
    };
  };

  useEffect(() => {
    fetchEntities()
      .then((r) => setEntities(r.entities.map((e) => e.name)))
      .catch((e) => setProblem(String(e)));
  }, []);

  const save = async () => {
    setChecked(new Set(["name", "inverse"]));
    const filled = required.validate();
    if (!filled || problems.name || problems.inverse || fromEntity === null || toEntity === null)
      return;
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
        <FormField size="medium" help={t("entityGraph.nameHelp")} docs="ontology/#relationship-types-between-entities">
          <TextInput
            label={t("entityGraph.nameLabel")}
            value={name}
            onChange={(e) => setName(e.currentTarget.value)}
            data-testid="entity-graph-type-name"
            {...nameField("name")}
          />
        </FormField>
        <FormField size="medium" help={t("entityGraph.inverseHelp")} docs="ontology/#relationship-types-between-entities">
          <TextInput
            label={t("entityGraph.inverseLabel")}
            value={inverse}
            onChange={(e) => setInverse(e.currentTarget.value)}
            data-testid="entity-graph-type-inverse"
            {...nameField("inverse")}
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
