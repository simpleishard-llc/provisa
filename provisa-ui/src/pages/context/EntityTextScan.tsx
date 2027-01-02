// Copyright (c) 2026 Kenneth Stott
// Canary: 2c8e4a6d-9f1b-4d3e-8a7c-6b0d2f4e9a35
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Alert, Button, Group, NumberInput, Text } from "@mantine/core";
import { PageLoading } from "../../components/PageLoading";
import {
  TEXT_SCAN_HANDLINGS,
  TEXT_SCAN_PLACEMENTS,
  fetchTextScanSettings,
  fetchTextScanStatus,
  saveTextScanSettings,
  scanTextNow,
  type TextScanHandling,
  type TextScanPlacement,
  type TextScanSettings,
  type TextScanStatus,
  type TextScanType,
} from "../../api/entityText";
import { DataMultiSelect, Select } from "../../components/Select";
import { FieldGroup, FormField, FormFooter, FormLayout } from "../../components/form/FormLayout";
import { PanelBody, PanelSection } from "../../components/list/PanelBody";
import { notifySuccess } from "../../lib/notifySuccess";

/**
 * REQ-2282: the text scanner's progress as one line, with Scan now for an Entities steward (every
 * tagged item scanned at once, outside the budget).
 */
export function TextScanLine() {
  const { t } = useTranslation();
  const [status, setStatus] = useState<TextScanStatus | null>(null);
  const [scanning, setScanning] = useState(false);
  const [problem, setProblem] = useState("");

  useEffect(() => {
    fetchTextScanStatus()
      .then(setStatus)
      .catch((e) => setProblem(String(e)));
  }, []);

  const scan = async () => {
    setScanning(true);
    setProblem("");
    try {
      setStatus(await scanTextNow());
    } catch (e) {
      setProblem(String(e));
    } finally {
      setScanning(false);
    }
  };

  if (status === null && !problem) return null;
  return (
    <Group gap="sm" wrap="nowrap" data-testid="text-scan-line">
      {status && (
        <Text fz="sm" c="dimmed" data-testid="text-scan-status">
          {status.line}
        </Text>
      )}
      {status?.can_scan && (
        <Button
          data-changes="true"
          size="xs"
          variant="light"
          loading={scanning}
          onClick={() => void scan()}
          data-testid="text-scan-now"
        >
          {t("entityTextScan.scanNow")}
        </Button>
      )}
      {problem && (
        <Text fz="sm" c="red" data-testid="text-scan-problem">
          {problem}
        </Text>
      )}
    </Group>
  );
}

/**
 * REQ-2282 (amended 2026-12-02): the org's setting for the types the statistical model detects in
 * prose. Each type (Person and the rest) is handled add, review or ignore, and optionally resolved
 * against table-based entities; then the placement, its budget and the minutes
 * between scans, which the Triggers page lists. Value types are never listed. Read by anyone reaching the Entities
 * domain, saved by the org's administrators.
 */
export function TextScanSettingsForm() {
  const { t } = useTranslation();
  const [held, setHeld] = useState<TextScanSettings | null>(null);
  const [types, setTypes] = useState<TextScanType[]>([]);
  const [placement, setPlacement] = useState<TextScanPlacement>("server");
  const [budget, setBudget] = useState<number | string>(0);
  const [minutes, setMinutes] = useState<number | string>(0);
  const [saving, setSaving] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  const take = (s: TextScanSettings) => {
    setHeld(s);
    setTypes(s.types);
    setPlacement(s.placement);
    setBudget(s.budget);
    setMinutes(s.interval_minutes);
  };

  useEffect(() => {
    fetchTextScanSettings()
      .then(take)
      .catch((e) => setProblem(String(e)));
  }, []);

  const change = (type: string, next: Partial<TextScanType>) =>
    setTypes((all) => all.map((row) => (row.type === type ? { ...row, ...next } : row)));

  const save = async () => {
    setSaving(true);
    setProblem(null);
    try {
      take(
        await saveTextScanSettings({
          types: types.map(({ type, handling, resolve_against }) => ({
            type,
            handling,
            resolve_against,
          })),
          placement,
          budget: typeof budget === "number" ? budget : Number(budget),
          interval_minutes: typeof minutes === "number" ? minutes : Number(minutes),
        }),
      );
      notifySuccess(t("entityTextScan.saved"));
    } catch (e) {
      setProblem(String(e));
    } finally {
      setSaving(false);
    }
  };

  if (held === null)
    return problem ? (
      <Alert color="red">{problem}</Alert>
    ) : (
      <PageLoading message={t("entityTextScan.loading")} />
    );
  const readOnly = !held.can_edit;
  const entityOptions = held.entities.map((name) => ({ value: name, label: name }));
  const handlingOptions = TEXT_SCAN_HANDLINGS.map((h) => ({
    value: h,
    label: t(`entityTextScan.handling.${h}`),
  }));

  return (
    <PanelBody data-testid="text-scan-settings">
      <PanelSection
        title={t("entityTextScan.typesTitle")}
        help={{ text: t("entityTextScan.intro"), docs: "ontology/#text-scanning" }}
      >
        <FormLayout>
          {types.map((row) => (
            <FieldGroup row key={row.type} data-testid={`text-scan-type-${row.type}`}>
              <FormField
                size="medium"
                help={t("entityTextScan.handlingHelp")}
                docs="ontology/#text-scanning"
              >
                <Select
                  label={t(`entityTextScan.type.${row.type}`)}
                  data={handlingOptions}
                  value={row.handling}
                  allowDeselect={false}
                  disabled={readOnly}
                  onChange={(v) => v && change(row.type, { handling: v as TextScanHandling })}
                  data-testid={`text-scan-handling-${row.type}`}
                />
              </FormField>
              <FormField
                size="medium"
                help={t("entityTextScan.resolveHelp")}
                docs="ontology/#text-scanning"
              >
                <DataMultiSelect
                  label={t("entityTextScan.resolveLabel")}
                  placeholder={
                    row.resolve_against.length === 0 ? t("entityTextScan.noEntity") : undefined
                  }
                  data={entityOptions}
                  value={row.resolve_against}
                  clearable
                  disabled={readOnly || row.handling === "ignore"}
                  onChange={(v) => change(row.type, { resolve_against: v })}
                  data-testid={`text-scan-resolve-${row.type}`}
                />
              </FormField>
            </FieldGroup>
          ))}
        </FormLayout>
      </PanelSection>
      <PanelSection title={t("entityTextScan.runTitle")}>
        <FormLayout>
          <FieldGroup>
            <FormField
              size="medium"
              help={t("entityTextScan.placementHelp")}
              docs="ontology/#text-scanning"
            >
              <Select
                label={t("entityTextScan.placementLabel")}
                data={TEXT_SCAN_PLACEMENTS.map((p) => ({
                  value: p,
                  label: t(`entityTextScan.placement.${p}`),
                }))}
                value={placement}
                allowDeselect={false}
                disabled={readOnly}
                onChange={(v) => v && setPlacement(v as TextScanPlacement)}
                data-testid="text-scan-placement"
              />
            </FormField>
            <FormField
              size="short"
              help={t("entityTextScan.budgetHelp")}
              docs="ontology/#text-scanning"
            >
              <NumberInput
                label={t("entityTextScan.budgetLabel")}
                min={1}
                allowDecimal={false}
                value={budget}
                disabled={readOnly}
                onChange={setBudget}
                data-testid="text-scan-budget"
              />
            </FormField>
            <FormField
              size="short"
              help={t("entityTextScan.intervalHelp")}
              docs="ontology/#text-scanning"
            >
              <NumberInput
                label={t("entityTextScan.intervalLabel")}
                min={1}
                allowDecimal={false}
                value={minutes}
                disabled={readOnly}
                onChange={setMinutes}
                data-testid="text-scan-interval"
              />
            </FormField>
          </FieldGroup>
        </FormLayout>
      </PanelSection>
      <FormLayout>
        {!readOnly && (
          <FormFooter
            onSave={save}
            saving={saving}
            problem={problem ?? undefined}
            saveProps={{ "data-testid": "text-scan-save" }}
          />
        )}
      </FormLayout>
    </PanelBody>
  );
}
