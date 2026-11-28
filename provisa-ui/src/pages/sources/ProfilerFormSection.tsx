// Copyright (c) 2026 Kenneth Stott
// Canary: c62f8e15-0b47-4a39-9d81-e3a5b7f0c294
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { NumberInput, Select, TextInput } from "@mantine/core";
import { useEffect } from "react";
import { useTranslation } from "react-i18next";
import { DRIFT_SEASONS, PROFILER_DEFAULTS } from "./profilerMapping";
import { FormField, FormFold, FormFolds, FormSection } from "../../components/form/FormLayout";

// A run default edited as a number: its mapping key, its i18n stem, whether it is whole, its minimum.
type NumberField = { key: string; stem: string; whole: boolean; min: number };
const DRIFT_FIELDS: NumberField[] = [
  { key: "drift_window", stem: "driftWindow", whole: true, min: 1 },
  { key: "drift_distance", stem: "driftDistance", whole: false, min: 0 },
  { key: "drift_slope", stem: "driftSlope", whole: false, min: 0 },
  { key: "drift_ks", stem: "driftKs", whole: false, min: 0 },
  { key: "drift_psi", stem: "driftPsi", whole: false, min: 0 },
];
const DEPENDENCE_FIELDS: NumberField[] = [
  { key: "correlation_max_columns", stem: "correlationMax", whole: true, min: 1 },
  { key: "joint_max_distinct", stem: "jointMaxDistinct", whole: true, min: 1 },
  { key: "category_max_columns", stem: "categoryMax", whole: true, min: 1 },
];

// REQ-1934: a Data Profiler source holds a name, a schedule and its run defaults, nothing else. The
// schedule is a cron expression, the recurrence scheduled triggers use; the run defaults are the cell
// budget above which a run profiles a sample (empty: every row), the low-cardinality threshold, the
// drift window, season and thresholds, the dependence bounds, and the rows sampled for classification
// (REQ-2147), each defaulted here for a new profiler. All travel in the
// source's mapping (provisa/profiler/source.py profiler_settings). They are the kind's own settings:
// a detail panel's Settings tab (REQ-2366).
export function ProfilerFormSection({
  authFields,
  setAuthFields,
}: {
  authFields: Record<string, string>;
  setAuthFields: (f: Record<string, string>) => void;
}) {
  const { t } = useTranslation();
  useEffect(() => {
    const missing = Object.entries(PROFILER_DEFAULTS).filter(([k]) => authFields[k] === undefined);
    if (missing.length > 0) setAuthFields({ ...authFields, ...Object.fromEntries(missing) });
  }, [authFields, setAuthFields]);
  const numberInput = (f: NumberField) => (
    <FormField help={t(`profilerFormSection.${f.stem}Description`)} size="medium" key={f.key}>
      <NumberInput
        label={t(`profilerFormSection.${f.stem}Label`)}
        required
        min={f.min}
        allowDecimal={!f.whole}
        value={authFields[f.key] ?? ""}
        onChange={(v) => setAuthFields({ ...authFields, [f.key]: v === "" ? "" : String(v) })}
        data-testid={
          f.key === "low_cardinality_max"
            ? "profiler-low-cardinality-input"
            : `profiler-${f.key}-input`
        }
      />
    </FormField>
  );
  return (
    <FormSection id="settings">
      <FormField size="full">
        <FormFolds id="profiler-form-groups">
          <FormFold value="schedule" title={t("profilerFormSection.groupSchedule")} defaultOpen>
            <FormField hint={t("profilerFormSection.cronDescription")} size="medium">
              <TextInput
                label={t("profilerFormSection.cronLabel")}
                placeholder="0 3 * * *"
                required
                value={authFields.cron ?? ""}
                onChange={(e) => setAuthFields({ ...authFields, cron: e.currentTarget.value })}
                data-testid="profiler-cron-input"
              />
            </FormField>
            <FormField help={t("profilerFormSection.sampleDescription")} size="medium">
              <NumberInput
                label={t("profilerFormSection.sampleLabel")}
                placeholder={t("profilerFormSection.samplePlaceholder")}
                min={1}
                allowDecimal={false}
                value={authFields.sample_above_cells ?? ""}
                onChange={(v) =>
                  setAuthFields({ ...authFields, sample_above_cells: v === "" ? "" : String(v) })
                }
                data-testid="profiler-sample-input"
              />
            </FormField>
            {numberInput({
              key: "low_cardinality_max",
              stem: "lowCardinality",
              whole: true,
              min: 1,
            })}
            {numberInput({
              key: "classification_sample",
              stem: "classificationSample",
              whole: true,
              min: 1,
            })}
          </FormFold>
          <FormFold value="drift" title={t("profilerFormSection.groupDrift")}>
            <FormField help={t("profilerFormSection.driftSeasonDescription")} size="medium">
              <Select
                label={t("profilerFormSection.driftSeasonLabel")}
                required
                allowDeselect={false}
                data={DRIFT_SEASONS.map((s) => ({
                  value: s,
                  label: t(`profilerFormSection.driftSeason_${s}`),
                }))}
                value={authFields.drift_season ?? null}
                onChange={(v) => v != null && setAuthFields({ ...authFields, drift_season: v })}
                data-testid="profiler-drift_season-input"
              />
            </FormField>
            {DRIFT_FIELDS.map(numberInput)}
          </FormFold>
          <FormFold value="dependence" title={t("profilerFormSection.groupDependence")}>
            {DEPENDENCE_FIELDS.map(numberInput)}
          </FormFold>
        </FormFolds>
      </FormField>
    </FormSection>
  );
}
