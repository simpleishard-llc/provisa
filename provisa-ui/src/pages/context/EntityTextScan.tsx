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
import { Select } from "../../components/Select";
import { FieldGroup, FormField, FormFooter, FormLayout } from "../../components/form/FormLayout";
import { PanelBody, PanelSection } from "../../components/list/PanelBody";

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

/** A type's handling choices: a type with no mapped entity can only be ignored. */
function handlingOptions(t: (k: string) => string, entity: string | null) {
  return TEXT_SCAN_HANDLINGS.map((h) => ({
    value: h,
    label: t(`entityTextScan.handling.${h}`),
    disabled: entity === null && h !== "ignore",
  }));
}

/**
 * REQ-2282 (amended 2026-11-30): the org's setting for the statistical model's entity types. Each
 * type is mapped to one entity and handled ignore, link only, review or add; the placement and its
 * budget. Value types are never listed. Read by anyone reaching the Entities domain, saved by the
 * org's administrators.
 */
export function TextScanSettingsForm({ onClose }: { onClose: () => void }) {
  const { t } = useTranslation();
  const [held, setHeld] = useState<TextScanSettings | null>(null);
  const [types, setTypes] = useState<TextScanType[]>([]);
  const [placement, setPlacement] = useState<TextScanPlacement>("server");
  const [budget, setBudget] = useState<number | string>(0);
  const [saving, setSaving] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);

  const take = (s: TextScanSettings) => {
    setHeld(s);
    setTypes(s.types);
    setPlacement(s.placement);
    setBudget(s.budget);
  };

  useEffect(() => {
    fetchTextScanSettings()
      .then(take)
      .catch((e) => setProblem(String(e)));
  }, []);

  const change = (type: string, next: Partial<TextScanType>) =>
    setTypes((all) =>
      all.map((row) => {
        if (row.type !== type) return row;
        const merged = { ...row, ...next };
        // A type whose entity is taken away can only be ignored.
        return merged.entity === null ? { ...merged, handling: "ignore" as const } : merged;
      }),
    );

  const save = async () => {
    setSaving(true);
    setProblem(null);
    setSaved(false);
    try {
      take(
        await saveTextScanSettings({
          types,
          placement,
          budget: typeof budget === "number" ? budget : Number(budget),
        }),
      );
      setSaved(true);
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
      <Text>{t("entityTextScan.loading")}</Text>
    );
  const readOnly = !held.can_edit;
  const entityOptions = held.entities.map((name) => ({ value: name, label: name }));

  return (
    <PanelBody data-testid="text-scan-settings">
      <PanelSection title={t("entityTextScan.typesTitle")} description={t("entityTextScan.intro")}>
        <FormLayout>
          {types.map((row) => (
            <FieldGroup row key={row.type} data-testid={`text-scan-type-${row.type}`}>
              <FormField size="medium">
                <Select
                  label={t(`entityTextScan.type.${row.type}`)}
                  placeholder={t("entityTextScan.noEntity")}
                  data={entityOptions}
                  value={row.entity}
                  clearable
                  disabled={readOnly}
                  onChange={(v) => change(row.type, { entity: v })}
                  data-testid={`text-scan-entity-${row.type}`}
                />
              </FormField>
              <FormField size="medium">
                <Select
                  label={t("entityTextScan.handlingLabel")}
                  data={handlingOptions(t, row.entity)}
                  value={row.handling}
                  allowDeselect={false}
                  disabled={readOnly}
                  onChange={(v) => v && change(row.type, { handling: v as TextScanHandling })}
                  data-testid={`text-scan-handling-${row.type}`}
                />
              </FormField>
            </FieldGroup>
          ))}
        </FormLayout>
      </PanelSection>
      <PanelSection title={t("entityTextScan.runTitle")}>
        <FormLayout>
          <FieldGroup>
            <FormField size="medium" hint={t("entityTextScan.placementHelp")}>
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
            <FormField size="short" hint={t("entityTextScan.budgetHelp")}>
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
          </FieldGroup>
        </FormLayout>
      </PanelSection>
      {saved && <Alert color="green">{t("entityTextScan.saved")}</Alert>}
      <FormLayout>
        {readOnly ? (
          <FormFooter panel onCancel={onClose} />
        ) : (
          <FormFooter
            panel
            onSave={save}
            saving={saving}
            onCancel={onClose}
            problem={problem ?? undefined}
            saveProps={{ "data-testid": "text-scan-save" }}
          />
        )}
      </FormLayout>
    </PanelBody>
  );
}
