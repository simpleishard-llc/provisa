// Copyright (c) 2026 Kenneth Stott
// Canary: 8f3c6a21-5d7e-4b90-a2f4-c63e1b8d5a07
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-413: what a discovery run looks at, set before anything runs. The kinds (Semantics greyed
// out when no vendor has a key), the model for this run, the source domains and tables, and the
// target, the same as the source unless that is unticked. Tables default to every table of the
// chosen domains, domains to those ticked in the Domains picker; only those are offered (REQ-2253)
// and system domains never are.
// At most how many requests the run makes is shown before Run, counted again as the scope changes:
// the count reads no table, so it is an upper bound, and it says how many tables are never read.
//
// A run after the first starts from the fields of the one before (`initial`): its kinds, model and
// sets. A value that no longer holds (a domain or table no longer offered, a vendor with no key, a
// model its vendor no longer lists) is left out and said; the rest is kept. Tables registered since
// that run in domains outside the source are named, with one action adding their domains to the
// source (and to a target of its own). "Reset to defaults" sets the form up as a first run.
//
// Key value overlap (REQ-413, amended 2026-12-10) is a choice of its own. With Semantics it measures
// the pairs whose model and Jev scores reach its cutoff; without Semantics it is the only test, and
// every candidate pair is measured. Ticked, it shows its cutoff, its sample size (the most non-null values read of each
// column), the share of a source's values in a key column at which a pair is a key relationship,
// and the most a pair scores when neither column is a key.
//
// Every threshold and sample size a run uses is set here before it starts (REQ-413, amended
// 2026-11-18): Tick from always, the sample values shown per column with Semantics, and Key value
// overlap's. Each starts as the person last set it, kept by the server when a run starts; "Reset to
// defaults" restores the defaults. The count says at most how many calls the run makes and how many
// table pairs they cover.

import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Alert, Button, Checkbox, Group, NumberInput, Text } from "@mantine/core";
import {
  countDiscoveryRun,
  fetchDiscoveryModels,
  fetchDiscoverySettings,
  fetchVendorModels,
  type DiscoveryCount,
  type DiscoveryModels,
  type DiscoveryRunKind,
  type DiscoveryRunSettings,
  type DiscoveryScope,
  type KeyValueSettings,
} from "../../api/admin";
import { isInternalDomain } from "../../lib/internalDomains";
import { useNumberSeparators } from "../../lib/numberSeparators";
import { useViewDomains } from "../../lib/viewDomains";
import { MultiSelect, type MultiSelectOption } from "../MultiSelect";
import { FormChecks, FormField, FormFooter, FormLayout } from "../form/FormLayout";
import { DiscoverModelField } from "./DiscoverModelField";
import { registeredSince, restoreSets, type LastRun, type RestoreNote } from "./restoreScope";

/** A registered table, as the scope offers it. */
export interface ScopeTable {
  id: number;
  domainId: string;
  tableName: string;
  /** When it was registered (ISO 8601); null only for a draft not yet registered. */
  registeredAt: string | null;
}

/** How long the scope stays unchanged before its requests are counted. */
export const COUNT_DEBOUNCE_MS = 400;

const errorText = (e: unknown) => (e instanceof Error ? e.message : String(e));

type Counted =
  | { state: "idle" }
  | { state: "counting" }
  | { state: "counted"; count: DiscoveryCount }
  | { state: "failed"; error: string };

/** The run's settings as the form starts them: the defaults after "Reset to defaults", else as
 *  the person last set them. Key value overlap and how a pair is measured are the run's "New run"
 *  left: a setting it did not record keeps the person's last. */
function startingSettings(
  read: DiscoveryRunSettings & { defaults: DiscoveryRunSettings },
  initial: LastRun | null,
  fromDefaults: boolean,
): DiscoveryRunSettings {
  if (fromDefaults) return read.defaults;
  const own = {
    threshold: read.threshold,
    samples_per_column: read.samples_per_column,
    key_values: read.key_values,
  };
  if (initial === null) return own;
  const { kinds, measure_cutoff, sample_size, contained_at, shared_ceiling } = initial.scope;
  const recorded = sample_size != null && contained_at != null && shared_ceiling != null;
  return {
    ...own,
    key_values: {
      ...read.key_values,
      ...(recorded ? { sample_size, contained_at, shared_ceiling } : {}),
      ...(kinds.includes("key_values") && measure_cutoff != null
        ? { chosen: true, cutoff: measure_cutoff }
        : { chosen: false }),
    },
  };
}

/** A setting from 0 to 1, entered as a whole percentage. */
function PercentField({
  label,
  hint,
  testId,
  value,
  onChange,
}: {
  label: string;
  hint: string;
  testId: string;
  value: number;
  onChange: (value: number) => void;
}) {
  return (
    <FormField size="medium" hint={hint}>
      <NumberInput
        label={label}
        data-testid={testId}
        value={Math.round(value * 100)}
        onChange={(v) => {
          if (typeof v === "number") onChange(v / 100);
        }}
        min={0}
        max={100}
        step={5}
        suffix="%"
        clampBehavior="strict"
        allowDecimal={false}
      />
    </FormField>
  );
}

/** A count of values, at least one. */
function CountField({
  label,
  hint,
  testId,
  value,
  step,
  onChange,
}: {
  label: string;
  hint: string;
  testId: string;
  value: number;
  step: number;
  onChange: (value: number) => void;
}) {
  const separators = useNumberSeparators();
  return (
    <FormField size="medium" hint={hint}>
      <NumberInput
        label={label}
        data-testid={testId}
        value={value}
        onChange={(v) => {
          if (typeof v === "number") onChange(v);
        }}
        min={1}
        step={step}
        {...separators}
        clampBehavior="strict"
        allowDecimal={false}
        allowNegative={false}
      />
    </FormField>
  );
}

export function DiscoverScopeForm({
  tables,
  defaultDomains,
  initial,
  fromDefaults,
  onReset,
  onCancel,
  onRun,
}: {
  tables: ScopeTable[];
  /** The domains ticked in the Domains picker. */
  defaultDomains: string[];
  /** The run before, whose fields this one starts from; null: the defaults. */
  initial: LastRun | null;
  /** Set up by "Reset to defaults": Key value overlap takes its defaults, not the person's own. */
  fromDefaults: boolean;
  /** Set the form up from the defaults. */
  onReset: () => void;
  onCancel: () => void;
  /** Start the run within ``domains``, the navbar filter's selection (null: no narrowing); a
   *  refusal is thrown with the server's words. */
  onRun: (scope: DiscoveryScope, domains: ReadonlySet<string> | null) => Promise<void>;
}) {
  const { t } = useTranslation();
  const [models, setModels] = useState<DiscoveryModels | null>(null);
  const [modelsError, setModelsError] = useState("");
  const [foreignKeys, setForeignKeys] = useState(
    initial === null || initial.scope.kinds.includes("foreign_keys"),
  );
  // REQ-2262: matching key names and types, asked by the review after registration; a run set
  // up from the defaults leaves it to be ticked.
  const [keyNames, setKeyNames] = useState(
    initial !== null && initial.scope.kinds.includes("key_names"),
  );
  // REQ-2262: the review after registration counts a relationship between its sets either way
  // round; a run started from it keeps that, nothing in the form sets it.
  const eitherWay = initial !== null && initial.scope.either_way;
  const [semantics, setSemantics] = useState(
    initial === null || initial.scope.kinds.includes("semantics"),
  );
  const [vendor, setVendor] = useState("");
  const [model, setModel] = useState("");
  // The run's settings; null until the person's own are read.
  const [settings, setSettings] = useState<DiscoveryRunSettings | null>(null);
  const [settingsError, setSettingsError] = useState("");
  const keyValues = settings?.key_values ?? null;
  const setKeyValues = (change: Partial<KeyValueSettings>) =>
    setSettings((s) => (s === null ? s : { ...s, key_values: { ...s.key_values, ...change } }));

  // REQ-2253: only the domains selected in the navbar's domain filter are offered, and the run is
  // asked within them: no table outside them is counted, read or proposed.
  const view = useViewDomains();
  const domains = useMemo(
    () =>
      [...new Set(tables.map((tb) => tb.domainId))]
        .filter((d) => !isInternalDomain(d) && (view === null || view.has(d)))
        .sort((a, b) => a.localeCompare(b)),
    [tables, view],
  );
  // Read once, as the form mounts: what the run before asked for, as the form can hold it now.
  const [restored] = useState(() =>
    initial === null ? null : restoreSets(initial, domains, tables),
  );
  const [modelNotes, setModelNotes] = useState<RestoreNote[]>([]);
  const [sourceDomains, setSourceDomains] = useState<string[]>(
    () => restored?.sourceDomains ?? defaultDomains.filter((d) => domains.includes(d)),
  );
  const [sourceTables, setSourceTables] = useState<string[]>(restored?.sourceTables ?? []);
  const [sameAsSource, setSameAsSource] = useState(restored?.sameAsSource ?? true);
  const [targetDomains, setTargetDomains] = useState<string[]>(restored?.targetDomains ?? []);
  const [targetTables, setTargetTables] = useState<string[]>(restored?.targetTables ?? []);
  const [counted, setCounted] = useState<Counted>({ state: "idle" });
  const [starting, setStarting] = useState(false);
  const [startError, setStartError] = useState("");

  useEffect(() => {
    let live = true;
    fetchDiscoverySettings()
      .then((read) => live && setSettings(startingSettings(read, initial, fromDefaults)))
      .catch((e) => live && setSettingsError(errorText(e)));
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- read once as the form mounts
  }, []);

  useEffect(() => {
    let live = true;
    fetchDiscoveryModels()
      .then((m) => {
        if (!live) return;
        setModels(m);
        if (!m.semantics_available) setSemantics(false);
        const assigned = () => {
          if (m.assigned) {
            setVendor(m.assigned.vendor);
            setModel(m.assigned.model);
          } else if (m.vendors.length > 0) {
            setVendor(m.vendors[0]);
            setModel("");
          }
        };
        // The run before named a model for itself (null: it ran the assigned one).
        const asked =
          initial !== null && initial.scope.vendor !== null && initial.scope.model !== null
            ? { vendor: initial.scope.vendor, model: initial.scope.model }
            : null;
        if (asked === null || !m.semantics_available) {
          assigned();
        } else if (!m.vendors.includes(asked.vendor)) {
          assigned();
          setModelNotes([{ kind: "vendorNoKey", vendor: asked.vendor }]);
        } else {
          setVendor(asked.vendor);
          setModel(asked.model);
          fetchVendorModels(asked.vendor)
            .then((listed) => {
              if (!live || listed.includes(asked.model)) return;
              assigned();
              setModelNotes([{ kind: "modelGone", ...asked }]);
            })
            // A vendor that lists no models takes a typed name, which nothing here can check:
            // the model stands, and the count or the run refuses it if the vendor does.
            .catch(() => undefined);
        }
      })
      .catch((e) => {
        if (!live) return;
        // Which models can run is not known: semantics cannot be asked for, and the reason is shown.
        setModelsError(errorText(e));
        setSemantics(false);
      });
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- read once as the form mounts
  }, []);

  const notes = [...(restored?.notes ?? []), ...modelNotes];
  const noteText = (note: RestoreNote) => {
    switch (note.kind) {
      case "domainsGone":
        return t("discoverDialog.restore.domainsGone", {
          count: note.names.length,
          names: note.names.join(", "),
        });
      case "tablesGone":
        return t("discoverDialog.restore.tablesGone", { count: note.count });
      case "vendorNoKey":
        return t("discoverDialog.restore.vendorNoKey", { vendor: note.vendor });
      case "modelGone":
        return t("discoverDialog.restore.modelGone", { vendor: note.vendor, model: note.model });
    }
  };

  const semanticsAvailable = models?.semantics_available === true;
  const asksSemantics = semantics && semanticsAvailable;
  const measures = keyValues !== null && keyValues.chosen;
  const kinds: DiscoveryRunKind[] = [
    ...(foreignKeys ? (["foreign_keys"] as const) : []),
    ...(keyNames ? (["key_names"] as const) : []),
    ...(asksSemantics ? (["semantics"] as const) : []),
    ...(measures ? (["key_values"] as const) : []),
  ];
  const assigned = models?.assigned ?? null;
  const isAssigned = assigned !== null && vendor === assigned.vendor && model === assigned.model;
  const modelIncomplete = asksSemantics && (!vendor || !model.trim());

  // Empty means every domain offered; tables, every table of the chosen domains.
  const effective = (chosen: string[]) => (chosen.length > 0 ? chosen : domains);
  // A run waits for the person's settings to be read: it sends every one of them.
  const scope: DiscoveryScope | null =
    kinds.length === 0 || modelIncomplete || settings === null
      ? null
      : {
          kinds,
          source_domains: effective(sourceDomains),
          source_tables: sourceTables.length > 0 ? sourceTables.map(Number) : null,
          target_same_as_source: sameAsSource,
          target_domains: sameAsSource ? [] : effective(targetDomains),
          target_tables: !sameAsSource && targetTables.length > 0 ? targetTables.map(Number) : null,
          vendor: asksSemantics && !isAssigned ? vendor : null,
          model: asksSemantics && !isAssigned ? model.trim() : null,
          threshold: settings.threshold,
          samples_per_column: settings.samples_per_column,
          measure_cutoff: measures ? settings.key_values.cutoff : null,
          sample_size: settings.key_values.sample_size,
          contained_at: settings.key_values.contained_at,
          shared_ceiling: settings.key_values.shared_ceiling,
          either_way: eitherWay && !sameAsSource,
        };
  const scopeKey = scope === null ? null : JSON.stringify(scope);

  useEffect(() => {
    if (scopeKey === null || models === null) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- nothing to count
      setCounted({ state: "idle" });
      return;
    }
    let live = true;
    setCounted({ state: "counting" });
    const timer = setTimeout(() => {
      countDiscoveryRun(JSON.parse(scopeKey) as DiscoveryScope, view)
        .then((count) => live && setCounted({ state: "counted", count }))
        .catch((e) => live && setCounted({ state: "failed", error: errorText(e) }));
    }, COUNT_DEBOUNCE_MS);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [scopeKey, models, view]);

  const domainOptions: MultiSelectOption[] = domains.map((d) => ({
    id: d,
    label: d || t("discoverDialog.noDomain"),
  }));
  const tableOptions = (chosen: string[]): MultiSelectOption[] => {
    const within = new Set(effective(chosen));
    return tables
      .filter((tb) => within.has(tb.domainId))
      .map((tb) => ({
        id: String(tb.id),
        label: tb.tableName,
        group: tb.domainId || t("discoverDialog.noDomain"),
      }));
  };
  // A table outside the domains now chosen leaves the selection with its domain.
  const keepWithin = (chosenTables: string[], chosenDomains: string[]) => {
    const within = new Set(effective(chosenDomains));
    return chosenTables.filter((id) =>
      tables.some((tb) => String(tb.id) === id && within.has(tb.domainId)),
    );
  };

  // Tables registered since the run before, in domains the source leaves out.
  const newOutside =
    initial === null
      ? []
      : tables.filter(
          (tb) =>
            domains.includes(tb.domainId) &&
            !effective(sourceDomains).includes(tb.domainId) &&
            registeredSince(tb, initial.startedAt),
        );
  const newDomains = [...new Set(newOutside.map((tb) => tb.domainId))].sort((a, b) =>
    a.localeCompare(b),
  );
  // Their domains join the source, and a target of its own; a table list set by hand takes every
  // table of them, since the list is what the run reads.
  const addNew = () => {
    const theirTables = tables
      .filter((tb) => newDomains.includes(tb.domainId))
      .map((tb) => String(tb.id));
    const widen = (chosenDomains: string[], chosenTables: string[]) => ({
      domains: [...chosenDomains, ...newDomains.filter((d) => !chosenDomains.includes(d))],
      tables: chosenTables.length > 0 ? [...chosenTables, ...theirTables] : chosenTables,
    });
    const source = widen(sourceDomains, sourceTables);
    setSourceDomains(source.domains);
    setSourceTables(source.tables);
    if (!sameAsSource && targetDomains.length > 0) {
      const target = widen(targetDomains, targetTables);
      setTargetDomains(target.domains);
      setTargetTables(target.tables);
    }
  };

  const run = async () => {
    if (scope === null) return;
    setStarting(true);
    setStartError("");
    try {
      await onRun(scope, view);
    } catch (e) {
      setStartError(errorText(e));
    } finally {
      setStarting(false);
    }
  };

  // REQ-413: without Semantics no model is asked, and Key value overlap measures every pair.
  const noRequests = measures
    ? `${t("discoverDialog.countNone")} ${t("discoverDialog.countEveryPair")}`
    : t("discoverDialog.countNone");
  const countLine = (count: DiscoveryCount) =>
    count.requests > 0
      ? `${t("discoverDialog.count", {
          count: count.requests,
          pairs: t("discoverDialog.tablePairs", { count: count.table_pairs }),
        })} ${t("discoverDialog.countAgain")}`
      : t("discoverDialog.countNone");

  return (
    <>
      <Text mb="md">{t("discoverDialog.intro")}</Text>
      {initial !== null && (
        <Group justify="space-between" align="center" mb="md" wrap="nowrap">
          <Text fz="sm" c="dimmed" data-testid="discover-from-last-run">
            {t("discoverDialog.restore.fromLastRun")}
          </Text>
          <Button
            variant="default"
            size="xs"
            onClick={onReset}
            data-testid="discover-reset-defaults"
            style={{ flexShrink: 0 }}
          >
            {t("discoverDialog.restore.reset")}
          </Button>
        </Group>
      )}
      {newOutside.length > 0 && (
        <Group justify="space-between" align="center" mb="md" wrap="nowrap">
          <Text fz="sm" data-testid="discover-new-tables">
            {t("discoverDialog.restore.newTables", {
              count: newOutside.length,
              domains: newDomains.map((d) => d || t("discoverDialog.noDomain")).join(", "),
            })}
          </Text>
          <Button
            variant="default"
            size="xs"
            onClick={addNew}
            data-testid="discover-add-new-tables"
            style={{ flexShrink: 0 }}
          >
            {t("discoverDialog.restore.addNewTables")}
          </Button>
        </Group>
      )}
      {notes.length > 0 && (
        <Alert color="yellow" mb="md" data-testid="discover-restore-notes">
          <Text fz="sm">{t("discoverDialog.restore.leftOut")}</Text>
          {notes.map((note) => (
            <Text key={noteText(note)} fz="sm">
              {noteText(note)}
            </Text>
          ))}
        </Alert>
      )}
      {modelsError && (
        <Alert color="red" mb="md" data-testid="discover-dialog-error">
          {modelsError}
        </Alert>
      )}
      {settingsError && (
        <Alert color="red" mb="md" data-testid="discover-settings-error">
          {settingsError}
        </Alert>
      )}
      <FormLayout>
        <FormChecks>
          <Checkbox
            label={t("discoverDialog.foreignKeys")}
            checked={foreignKeys}
            onChange={(e) => setForeignKeys(e.currentTarget.checked)}
            data-testid="discover-kind-foreign-keys"
          />
          <Checkbox
            label={t("discoverDialog.keyNames")}
            checked={keyNames}
            onChange={(e) => setKeyNames(e.currentTarget.checked)}
            data-testid="discover-kind-key-names"
          />
          <Checkbox
            label={
              models !== null && !semanticsAvailable
                ? t("discoverDialog.semanticsNoKey")
                : t("discoverDialog.semantics")
            }
            checked={semantics && semanticsAvailable}
            disabled={!semanticsAvailable}
            onChange={(e) => setSemantics(e.currentTarget.checked)}
            data-testid="discover-kind-semantics"
          />
          {keyValues !== null && (
            <Checkbox
              label={t("discoverDialog.keyValues")}
              checked={keyValues.chosen}
              onChange={(e) => setKeyValues({ chosen: e.currentTarget.checked })}
              data-testid="discover-kind-key-values"
            />
          )}
        </FormChecks>
        {settings !== null && (
          <PercentField
            label={t("discoverDialog.threshold")}
            hint={t("discoverDialog.thresholdHint")}
            testId="discover-threshold"
            value={settings.threshold}
            onChange={(threshold) => setSettings((s) => (s === null ? s : { ...s, threshold }))}
          />
        )}
        {asksSemantics && settings !== null && (
          <CountField
            label={t("discoverDialog.samplesPerColumn")}
            hint={t("discoverDialog.samplesPerColumnHint")}
            testId="discover-samples-per-column"
            value={settings.samples_per_column}
            step={1}
            onChange={(samples_per_column) =>
              setSettings((s) => (s === null ? s : { ...s, samples_per_column }))
            }
          />
        )}
        {measures && (
          <PercentField
            label={t("discoverDialog.cutoff")}
            hint={t("discoverDialog.cutoffHint")}
            testId="discover-measure-cutoff"
            value={keyValues.cutoff}
            onChange={(cutoff) => setKeyValues({ cutoff })}
          />
        )}
        {/* Every run measures what would start selected (REQ-413, amended 2026-12-23). */}
        {keyValues !== null && (
          <>
            <CountField
              label={t("discoverDialog.sampleSize")}
              hint={t("discoverDialog.sampleSizeHint")}
              testId="discover-sample-size"
              value={keyValues.sample_size}
              step={1000}
              onChange={(sample_size) => setKeyValues({ sample_size })}
            />
            <PercentField
              label={t("discoverDialog.containedAt")}
              hint={t("discoverDialog.containedAtHint")}
              testId="discover-contained-at"
              value={keyValues.contained_at}
              onChange={(contained_at) => setKeyValues({ contained_at })}
            />
            <PercentField
              label={t("discoverDialog.sharedCeiling")}
              hint={t("discoverDialog.sharedCeilingHint")}
              testId="discover-shared-ceiling"
              value={keyValues.shared_ceiling}
              onChange={(shared_ceiling) => setKeyValues({ shared_ceiling })}
            />
          </>
        )}
        {models !== null && semanticsAvailable && (
          <DiscoverModelField
            models={models}
            vendor={vendor}
            model={model}
            onChange={(v, m) => {
              setVendor(v);
              setModel(m);
            }}
            disabled={!asksSemantics}
          />
        )}
        <FormField
          size="long"
          hint={t("discoverDialog.domainsHint")}
          data-testid="discover-source-domains"
        >
          <MultiSelect
            label={t("discoverDialog.sourceDomains")}
            options={domainOptions}
            value={sourceDomains}
            onChange={(next) => {
              setSourceDomains(next);
              setSourceTables((chosen) => keepWithin(chosen, next));
            }}
          />
        </FormField>
        <FormField
          size="long"
          hint={t("discoverDialog.tablesHint")}
          data-testid="discover-source-tables"
        >
          <MultiSelect
            label={t("discoverDialog.sourceTables")}
            options={tableOptions(sourceDomains)}
            value={sourceTables}
            onChange={setSourceTables}
          />
        </FormField>
        <FormChecks>
          <FormField
            size="long"
            docs="admin/#relationship-discovery"
            help={t("discoverDialog.sameAsSourceHelp")}
          >
            <Checkbox
              label={t("discoverDialog.sameAsSource")}
              checked={sameAsSource}
              onChange={(e) => setSameAsSource(e.currentTarget.checked)}
              data-testid="discover-same-as-source"
            />
          </FormField>
        </FormChecks>
        {!sameAsSource && (
          <>
            <FormField
              size="long"
              hint={t("discoverDialog.domainsHint")}
              data-testid="discover-target-domains"
            >
              <MultiSelect
                label={t("discoverDialog.targetDomains")}
                options={domainOptions}
                value={targetDomains}
                onChange={(next) => {
                  setTargetDomains(next);
                  setTargetTables((chosen) => keepWithin(chosen, next));
                }}
              />
            </FormField>
            <FormField
              size="long"
              hint={t("discoverDialog.tablesHint")}
              data-testid="discover-target-tables"
            >
              <MultiSelect
                label={t("discoverDialog.targetTables")}
                options={tableOptions(targetDomains)}
                value={targetTables}
                onChange={setTargetTables}
              />
            </FormField>
          </>
        )}
        <FormField size="full">
          {counted.state === "failed" ? (
            <Alert color="red" data-testid="discover-count-error">
              {counted.error}
            </Alert>
          ) : (
            <>
              <Text fz="sm" c="dimmed" data-testid="discover-count" aria-live="polite">
                {counted.state === "counted" ? (
                  <>
                    {asksSemantics ? countLine(counted.count) : noRequests}{" "}
                    {t("discoverDialog.tables", {
                      source: counted.count.source_tables,
                      target: counted.count.target_tables,
                    })}
                  </>
                ) : counted.state === "counting" ? (
                  t("discoverDialog.counting")
                ) : null}
              </Text>
              {counted.state === "counted" && asksSemantics && counted.count.requests > 0 && (
                <Text fz="sm" c="dimmed" data-testid="discover-count-bound">
                  {t("discoverDialog.countBound")}
                </Text>
              )}
              {counted.state === "counted" && counted.count.tables_not_read > 0 && (
                <Text fz="sm" c="dimmed" data-testid="discover-not-read">
                  {t("discoverDialog.notRead", { count: counted.count.tables_not_read })}
                </Text>
              )}
            </>
          )}
        </FormField>
        {startError && (
          <FormField size="full">
            <Alert color="red" data-testid="discover-start-error">
              {startError}
            </Alert>
          </FormField>
        )}
        <FormFooter
          onCancel={onCancel}
          cancelProps={{ "data-testid": "discover-cancel" }}
          action={
            <Button
              onClick={() => void run()}
              loading={starting}
              disabled={
                (models === null && !modelsError) ||
                scope === null ||
                counted.state === "failed" ||
                starting
              }
              data-changes="true"
              data-testid="discover-run"
            >
              {t("discoverDialog.run")}
            </Button>
          }
        />
      </FormLayout>
    </>
  );
}
