// Copyright (c) 2026 Kenneth Stott
// Canary: 938fb033-8525-4c25-a0fb-cab187faba70
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useMemo, useState } from "react";
import { PanelBody } from "../../components/list/PanelBody";
import { usePanelDirty } from "../../components/list/panelLeave";
import { useTranslation } from "react-i18next";
import {
  ActionIcon,
  Alert,
  Button,
  Group,
  Input,
  SegmentedControl,
  Stack,
  Text,
  TextInput,
} from "@mantine/core";
import { DataMultiSelect as MultiSelect, Select } from "../../components/Select";
import { Trash2 } from "lucide-react";
import { useRegisterEntity, useRegisterFact, useTables } from "../../hooks/useAdminQueries";
import type { Domain } from "../../types/admin";
import { FieldLabel } from "./FieldLabel";
import { TimeTravelSection } from "./TimeTravelSection";
import { relationName } from "../../naming";
import { serverMessage } from "../../i18n/serverMessage";
import { FieldGroup, FormField, FormFooter, FormLayout } from "../../components/form/FormLayout";
import { assignableDomainIds } from "../../lib/internalDomains";
import {
  AGGS as _AGGS,
  colLabel,
  isKeyable as _isKeyable,
  isNumeric as _isNumeric,
  isUserTable as _isUserTable,
} from "./modeling/columns";
import { notifySuccess } from "../../lib/notifySuccess";

// REQ-1164: declarative entity/fact modeling. The form collects the spec and the backend lowers it
// to the underlying MV (+ relationships) — the star dimension/fact or Data Vault hub/satellite/link.

interface ModelingFormProps {
  domains: Domain[];
  onSuccess: () => void;
  onCancel: () => void;
}

interface DimRow {
  entity: string;
  via: string;
}

export function ModelingForm({ domains, onSuccess, onCancel }: ModelingFormProps) {
  const { t } = useTranslation();
  const { registerEntity } = useRegisterEntity();
  const { registerFact } = useRegisterFact();
  const { tables } = useTables({ inPage: true });
  const [kind, setKind] = useState<"entity" | "fact">("entity");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // On success the dialog switches to a confirmation panel (what was created + how to revise it)
  // rather than silently closing — the modeling form is create-only, so the user needs to know the
  // result is now an ordinary table edited elsewhere. null = still editing the form.
  const [created, setCreated] = useState<{
    kind: "entity" | "fact";
    name: string;
    domainId: string;
    historized: boolean;
    dimCount: number;
  } | null>(null);

  const [name, setName] = useState("");
  const [source, setSource] = useState<string | null>(null);
  const [domainId, setDomainId] = useState("");
  // entity
  const [key, setKey] = useState<string[]>([]);
  const [attributes, setAttributes] = useState<string[]>([]);
  // REQ-2109: Time Travel. The entity's key is its business key; Bitemporal adds the valid-time
  // and recorded-time columns, and Off clears them.
  const [historized, setHistorized] = useState(false);
  const [validTime, setValidTime] = useState<string | null>(null);
  const [recordedTime, setRecordedTime] = useState<string | null>(null);
  const historyChoice = {
    on: historized,
    onToggle: (on: boolean) => {
      setHistorized(on);
      if (!on) {
        setValidTime(null);
        setRecordedTime(null);
      }
    },
  };
  // fact
  const [grain, setGrain] = useState<string[]>([]);
  const [measures, setMeasures] = useState<Record<string, string>>({}); // column -> agg
  const [dimensions, setDimensions] = useState<DimRow[]>([]);
  // Leaving the panel with something entered asks first (the panel's one mechanism).
  usePanelDirty(
    Boolean(name || source || key.length || attributes.length || grain.length) ||
      Object.keys(measures).length > 0 ||
      dimensions.length > 0,
    name || (source ?? ""),
  );

  // Source relations and their columns come from the user-defined registered tables, referenced as
  // {domain}.{table_name} — the domain-namespaced query-surface name the view lowers to.
  const userTables = useMemo(() => tables.filter(_isUserTable), [tables]);
  const sourceOptions = useMemo(
    () => userTables.map((tbl) => ({ value: relationName(tbl), label: relationName(tbl) })),
    [userTables],
  );
  const selectedTable = useMemo(
    () => userTables.find((tbl) => relationName(tbl) === source) ?? null,
    [userTables, source],
  );
  const columns = selectedTable?.columns ?? [];
  const entityOptions = useMemo(
    () => userTables.map((tbl) => ({ value: tbl.tableName, label: tbl.tableName })),
    [userTables],
  );

  const allColumnOptions = columns.map((c) => ({ value: c.columnName, label: colLabel(c) }));
  const keyColumnOptions = columns.map((c) => ({
    value: c.columnName,
    label: _isKeyable(c) ? colLabel(c) : `${colLabel(c)} — ${t("modelingForm.notKeyable")}`,
    disabled: !_isKeyable(c),
  }));
  const numericColumnOptions = columns.filter(_isNumeric).map((c) => ({
    value: c.columnName,
    label: colLabel(c),
  }));

  const noSource = !selectedTable;

  const submit = async () => {
    setError(null);
    if (!name.trim() || !source || !domainId) {
      setError(t("modelingForm.errorRequired"));
      return;
    }
    setBusy(true);
    try {
      let result;
      if (kind === "entity") {
        result = await registerEntity({
          name: name.trim(),
          source,
          domainId,
          key,
          attributes,
          // Provisa picks how the versions are kept: scd2 and snapshot lower alike since REQ-2109,
          // to the key as business key with the two times; scd2 records that history is kept.
          history: historized ? "scd2" : "none",
          ...(historized ? { validTime, recordedTime } : {}),
        });
      } else {
        const parsedMeasures = Object.entries(measures).map(([column, agg]) => ({ column, agg }));
        const parsedDims = dimensions
          .filter((d) => d.entity && d.via)
          .map((d) => ({ entity: d.entity, via: d.via }));
        result = await registerFact({
          name: name.trim(),
          source,
          domainId,
          grain,
          measures: parsedMeasures,
          dimensions: parsedDims,
        });
      }
      if (!result.success) {
        setError(serverMessage(result, result.message));
        return;
      }
      // REQ-2386: the creation is confirmed by a toast; the panel keeps what to do next.
      notifySuccess(t("modelingForm.createdTitle", { name: name.trim() }));
      setCreated({
        kind,
        name: name.trim(),
        domainId,
        historized: kind === "entity" && historized,
        dimCount: dimensions.filter((d) => d.entity && d.via).length,
      });
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  if (created) {
    const kindLabel = t(`modelingForm.${created.kind}`);
    return (
      <PanelBody data-testid="modeling-created">
        <Stack gap="xs">
          <Text size="sm">
            {t("modelingForm.createdMv", {
              kind: kindLabel,
              name: created.name,
              domain: created.domainId,
            })}
          </Text>
          {created.historized && <Text size="sm">{t("modelingForm.createdHistory")}</Text>}
          {created.dimCount > 0 && (
            <Text size="sm">{t("modelingForm.createdDims", { count: created.dimCount })}</Text>
          )}
          <Text size="sm" fw={600} mt="xs">
            {t("modelingForm.reviseTitle")}
          </Text>
          <Text size="sm">{t("modelingForm.reviseBody", { name: created.name })}</Text>
        </Stack>
        <Group justify="flex-start">
          <Button onClick={onSuccess} data-testid="modeling-done">
            {t("modelingForm.done")}
          </Button>
          <Button
            variant="default"
            onClick={() => {
              setCreated(null);
              setName("");
              setSource(null);
              setKey([]);
              setAttributes([]);
              setHistorized(false);
              setValidTime(null);
              setRecordedTime(null);
              setGrain([]);
              setMeasures({});
              setDimensions([]);
            }}
            data-testid="modeling-create-another"
          >
            {t("modelingForm.createAnother")}
          </Button>
        </Group>
      </PanelBody>
    );
  }

  return (
    <PanelBody>
      <FormLayout>
        {/* What is being modelled decides the fields that follow, so it comes first. */}
        <FormField
          size="medium"
          docs="modeling/#what-entities-and-facts-are"
          help={t("modelingForm.kindHelp")}
        >
          <Input.Wrapper label={t("modelingForm.kindLabel")}>
            <SegmentedControl
              // The width of its field, so its label stands above it as a box's does.
              fullWidth
              data-testid="modeling-kind"
              value={kind}
              onChange={(v) => setKind(v as "entity" | "fact")}
              data={[
                { value: "entity", label: t("modelingForm.entity") },
                { value: "fact", label: t("modelingForm.fact") },
              ]}
            />
          </Input.Wrapper>
        </FormField>
        {error && (
          <FormField size="full">
            <Alert color="red" data-testid="modeling-error">
              {error}
            </Alert>
          </FormField>
        )}
        <FormField
          size="medium"
          docs="modeling/#the-model-form-admin-ui"
          help={t("modelingForm.nameHelp")}
        >
          <TextInput
            label={t("modelingForm.nameLabel")}
            required
            value={name}
            onChange={(e) => setName(e.currentTarget.value)}
            placeholder={kind === "entity" ? "Customer" : "Sales"}
            data-testid="modeling-name"
          />
        </FormField>
        <FormField
          size="long"
          docs="modeling/#the-model-form-admin-ui"
          help={t("modelingForm.sourceHelp")}
        >
          <Select
            label={t("modelingForm.sourceLabel")}
            required
            searchable
            data={sourceOptions}
            value={source}
            onChange={setSource}
            placeholder={kind === "entity" ? "raw.customers" : "raw.orders"}
            comboboxProps={{ withinPortal: true }}
            data-testid="modeling-source"
          />
        </FormField>
        <FormField
          size="medium"
          docs="modeling/#the-model-form-admin-ui"
          help={t("modelingForm.domainHelp")}
        >
          <Select
            label={t("modelingForm.domainLabel")}
            required
            data={assignableDomainIds(domains.map((d) => d.id))}
            value={domainId}
            onChange={(v) => setDomainId(v ?? "")}
            comboboxProps={{ withinPortal: true }}
            data-testid="modeling-domain"
          />
        </FormField>
        {kind === "entity" ? (
          <>
            <FormField
              size="long"
              docs="modeling/#entity-fields"
              help={t("modelingForm.keyHelp")}
              hint={t("modelingForm.keyHint")}
            >
              <MultiSelect
                label={t("tableEditForm.businessKeyLabel")}
                required
                searchable
                data={keyColumnOptions}
                value={key}
                onChange={setKey}
                disabled={noSource}
                placeholder={noSource ? t("modelingForm.selectSourceFirst") : "id"}
                comboboxProps={{ withinPortal: true }}
                data-testid="modeling-key"
              />
            </FormField>
            <FormField
              size="long"
              docs="modeling/#entity-fields"
              help={t("modelingForm.attributesHelp")}
            >
              <MultiSelect
                label={t("modelingForm.attributesLabel")}
                searchable
                data={allColumnOptions}
                value={attributes}
                onChange={setAttributes}
                disabled={noSource}
                placeholder={noSource ? t("modelingForm.selectSourceFirst") : "name, region, tier"}
                comboboxProps={{ withinPortal: true }}
                data-testid="modeling-attributes"
              />
            </FormField>
            {!noSource && (
              <FormField size="full">
                <Button
                  variant="subtle"
                  size="compact-xs"
                  w="fit-content"
                  onClick={() => setAttributes(columns.map((c) => c.columnName))}
                  data-testid="modeling-attributes-all"
                >
                  {t("modelingForm.selectAll")}
                </Button>
              </FormField>
            )}
            <TimeTravelSection
              choice={historyChoice}
              value={{ businessKey: key, validTime, recordedTime }}
              columns={columns.map((c) => c.columnName)}
              onChange={(next) => {
                setValidTime(next.validTime);
                setRecordedTime(next.recordedTime);
              }}
              locked={false}
              withBusinessKey={false}
            />
          </>
        ) : (
          <>
            <FormField
              size="long"
              docs="modeling/#fact-fields"
              help={t("modelingForm.grainHelp")}
              hint={t("modelingForm.keyHint")}
            >
              <MultiSelect
                label={t("modelingForm.grainLabel")}
                required
                searchable
                data={keyColumnOptions}
                value={grain}
                onChange={setGrain}
                disabled={noSource}
                placeholder={noSource ? t("modelingForm.selectSourceFirst") : "order_id"}
                comboboxProps={{ withinPortal: true }}
                data-testid="modeling-grain"
              />
            </FormField>
            <FormField
              size="long"
              docs="modeling/#measures-and-aggregations"
              help={t("modelingForm.measuresHelp")}
              hint={t("modelingForm.measuresHint")}
            >
              <MultiSelect
                label={t("modelingForm.measuresLabel")}
                searchable
                data={numericColumnOptions}
                value={Object.keys(measures)}
                onChange={(cols) =>
                  setMeasures((prev) => {
                    const next: Record<string, string> = {};
                    for (const c of cols) next[c] = prev[c] ?? "sum";
                    return next;
                  })
                }
                disabled={noSource}
                placeholder={noSource ? t("modelingForm.selectSourceFirst") : "amount, quantity"}
                comboboxProps={{ withinPortal: true }}
                data-testid="modeling-measures"
              />
            </FormField>
            {Object.keys(measures).map((col) => (
              // How each chosen measure is aggregated: a short field under the column's name.
              <FormField size="short" key={col}>
                <Select
                  label={col}
                  data={_AGGS.map((a) => ({ value: a, label: a }))}
                  value={measures[col]}
                  onChange={(v) => setMeasures((prev) => ({ ...prev, [col]: v ?? "sum" }))}
                  comboboxProps={{ withinPortal: true }}
                  allowDeselect={false}
                  data-testid={`modeling-measure-agg-${col}`}
                />
              </FormField>
            ))}
            <FormField size="full">
              {/* In the label slot, so it is the size and weight of the form's other labels. */}
              <Input.Label component="div">
                <FieldLabel
                  text={t("modelingForm.dimensionsLabel")}
                  docs="modeling/#fact-fields"
                  help={t("modelingForm.dimensionsHelp")}
                />
              </Input.Label>
            </FormField>
            {dimensions.map((dim, i) => (
              // One dimension of the list: its two boxes share the row, the remove level with them.
              <FieldGroup row className="form-field-group--bare" key={i}>
                <FormField size="medium">
                  <Select
                    placeholder={t("modelingForm.dimensionEntity")}
                    searchable
                    data={entityOptions}
                    value={dim.entity || null}
                    onChange={(v) =>
                      setDimensions((prev) =>
                        prev.map((d, j) => (j === i ? { ...d, entity: v ?? "" } : d)),
                      )
                    }
                    comboboxProps={{ withinPortal: true }}
                    data-testid={`modeling-dim-entity-${i}`}
                  />
                </FormField>
                <FormField size="medium">
                  <Select
                    placeholder={t("modelingForm.dimensionVia")}
                    searchable
                    data={allColumnOptions}
                    value={dim.via || null}
                    onChange={(v) =>
                      setDimensions((prev) =>
                        prev.map((d, j) => (j === i ? { ...d, via: v ?? "" } : d)),
                      )
                    }
                    disabled={noSource}
                    comboboxProps={{ withinPortal: true }}
                    data-testid={`modeling-dim-via-${i}`}
                  />
                </FormField>
                <ActionIcon
                  variant="subtle"
                  color="red"
                  onClick={() => setDimensions((prev) => prev.filter((_, j) => j !== i))}
                  data-testid={`modeling-dim-remove-${i}`}
                >
                  <Trash2 size={16} />
                </ActionIcon>
              </FieldGroup>
            ))}
            <FormField size="full">
              <Button
                variant="light"
                size="xs"
                onClick={() => setDimensions((prev) => [...prev, { entity: "", via: "" }])}
                data-testid="modeling-dim-add"
              >
                {t("modelingForm.addDimension")}
              </Button>
            </FormField>
          </>
        )}
        {/* Creating the model is not a save of this form: it keeps its word, first; Cancel follows. */}
        <FormFooter
          panel
          onCancel={onCancel}
          action={
            <Button onClick={submit} loading={busy} data-testid="modeling-submit">
              {t("modelingForm.submit")}
            </Button>
          }
        />
      </FormLayout>
    </PanelBody>
  );
}
