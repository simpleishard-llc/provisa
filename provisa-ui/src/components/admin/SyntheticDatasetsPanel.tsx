// Copyright (c) 2026 Kenneth Stott
// Canary: 8f2d6b19-0e47-4a3c-9b85-d1c7e4a0f263
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  Alert,
  Badge,
  Button,
  Checkbox,
  Group,
  NumberInput,
  Stack,
  Table,
  Text,
  TextInput,
  Title,
} from "@mantine/core";
import { Select } from "../Select";
import {
  defineDataset,
  dropDataset,
  fetchDatasets,
  fetchProfileRuns,
  fetchRelationships,
  fetchReport,
  generateDataset,
  type DatasetRelationship,
  type FanoutCondition,
  type ProfiledTableRuns,
  type ReportRow,
  type SyntheticDataset,
} from "../../api/synthetic";
import { DatasetAssertions } from "./synthetic/DatasetAssertions";
import { DatasetConditions } from "./synthetic/DatasetConditions";
import { ListTable, ListRow } from "../list/ListTable";
import { SortGroupTable } from "../list/SortGroupTable";
import { FormChecks, FormField, FormFooter, FormLayout } from "../form/FormLayout";

const PROD = "prod";

function num(v: number | null): string {
  if (v == null) return "";
  return Number.isInteger(v) ? String(v) : v.toPrecision(4);
}

// The report's own measures beside the profile comparison's (REQ-1939): an assertion's result
// and each conditional fan-out's parents and children.
const OWN_MEASURES = new Set([
  "assertion",
  "conditional_parents",
  "conditional_children",
  "privacy_guarantee",
  "privacy_epsilon",
  "privacy_epsilon_family",
  "privacy_dropped",
  "privacy_mostly_noise",
  "privacy_epsilon_charged",
  "closeness",
  "closeness_threshold",
  "closeness_redrawn",
  "closeness_dropped",
  "closeness_cascaded",
  "closeness_distance",
  "closeness_nndr",
  "closeness_membership_auc",
  "dependence_spearman",
  "dependence_copula_shrink",
  "dependence_kept_own",
  "dependence_network_not_kept",
]);

// REQ-1939: an environment's synthetic datasets -- defined, generated, regenerated and dropped
// beside the environment's other settings. Production holds none, so it is not offered.
export function SyntheticDatasetsPanel({
  envs,
  onCreateEnvironment,
}: {
  envs: string[];
  /** Takes the reader to the page's own form that creates an environment. */
  onCreateEnvironment: () => void;
}) {
  const { t } = useTranslation();
  const choices = envs.filter((e) => e !== PROD);
  // The environment shown is the one picked, else the first offered. It is read from the list on
  // each render, not copied once: the Environments page mounts this tab before its list has loaded,
  // and a copy taken then stayed empty after the environments arrived.
  const [pickedEnv, setEnv] = useState<string | null>(null);
  const env = pickedEnv !== null && choices.includes(pickedEnv) ? pickedEnv : (choices[0] ?? null);
  const [datasets, setDatasets] = useState<SyntheticDataset[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [report, setReport] = useState<{ id: string; rows: ReportRow[] } | null>(null);
  // The define form.
  const [name, setName] = useState("");
  const [seed, setSeed] = useState<number>(1);
  const [scale, setScale] = useState<number>(1);
  const [profileEnv, setProfileEnv] = useState<string>(PROD);
  const [runs, setRuns] = useState<ProfiledTableRuns[]>([]);
  const [picked, setPicked] = useState<Record<number, { runId: string; scale: number | null }>>({});
  const [relationships, setRelationships] = useState<DatasetRelationship[]>([]);
  const [conditions, setConditions] = useState<FanoutCondition[]>([]);
  const [assertions, setAssertions] = useState<string[]>([]);
  const [epsilon, setEpsilon] = useState<number | null>(null);
  const [closeness, setCloseness] = useState<{ threshold: number; draws: number } | null>(null);

  const reload = useCallback(() => {
    if (!env) return;
    fetchDatasets(env)
      .then(setDatasets)
      .catch((e: Error) => setError(e.message));
  }, [env]);
  useEffect(reload, [reload]);

  useEffect(() => {
    if (!env) return;
    fetchRelationships(env)
      .then(setRelationships)
      .catch((e: Error) => setError(e.message));
  }, [env]);

  useEffect(() => {
    if (!env) return;
    fetchProfileRuns(env, profileEnv)
      .then(setRuns)
      .catch((e: Error) => setError(e.message));
  }, [env, profileEnv]);

  const act = async (label: string, work: () => Promise<unknown>) => {
    setBusy(label);
    setError(null);
    try {
      await work();
      reload();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  };

  if (!env) {
    return (
      <Group gap="sm" wrap="wrap">
        <Text size="sm" c="dimmed" data-testid="synthetic-no-env">
          {t("syntheticDatasets.noEnvironment")}
        </Text>
        <Button size="xs" onClick={onCreateEnvironment} data-testid="synthetic-create-env">
          {t("syntheticDatasets.createEnvironment")}
        </Button>
      </Group>
    );
  }

  const define = () =>
    act("define", () =>
      defineDataset(env, name.trim(), {
        seed,
        scale,
        tables: Object.entries(picked).map(([id, p]) => ({
          tableId: Number(id),
          profileEnv,
          runId: p.runId,
          scale: p.scale,
        })),
        fanoutConditions: conditions,
        assertions,
        privateEpsilon: epsilon,
        closenessThreshold: closeness?.threshold ?? null,
        closenessDraws: closeness?.draws ?? null,
      }),
    );
  const generated = relationships.filter(
    (r) => picked[r.parentTableId] !== undefined && picked[r.childTableId] !== undefined,
  );
  const measureLabel = (m: string) =>
    OWN_MEASURES.has(m) ? t(`syntheticDatasets.measure_${m}`) : m;
  const syntheticCell = (r: ReportRow) => {
    if (r.measure !== "assertion") return num(r.synthetic);
    if (r.synthetic == null) return t("syntheticDatasets.assertionError");
    return r.synthetic === 1
      ? t("syntheticDatasets.assertionTrue")
      : t("syntheticDatasets.assertionFalse");
  };

  return (
    <Stack gap="md" data-testid="synthetic-panel">
      <Title order={4}>{t("syntheticDatasets.title")}</Title>
      <Text size="sm" c="dimmed">
        {t("syntheticDatasets.intro")}
      </Text>
      <FormLayout>
        <FormField size="medium">
          <Select
            label={t("syntheticDatasets.environment")}
            data={choices}
            value={env}
            onChange={setEnv}
            allowDeselect={false}
            data-testid="synthetic-env"
          />
        </FormField>
      </FormLayout>
      {error && (
        <Alert color="red" data-testid="synthetic-error">
          {error}
        </Alert>
      )}
      <SortGroupTable
        testPrefix="synthetic"
        testId="synthetic-datasets"
        rows={datasets}
        columns={[
          { key: "name", label: t("syntheticDatasets.colName"), sortValue: (d) => d.id },
          {
            key: "status",
            label: t("syntheticDatasets.colStatus"),
            sortValue: (d) => d.status,
            groupValue: (d) => d.status,
          },
          { key: "scale", label: t("syntheticDatasets.colScale"), sortValue: (d) => d.scale },
          {
            key: "tables",
            label: t("syntheticDatasets.colTables"),
            sortValue: (d) => d.tables.length,
          },
        ]}
        headers={[{ col: "name" }, { col: "status" }, { col: "scale" }, { col: "tables" }, ""]}
        colSpan={5}
        rowKey={(d) => d.id}
        render={(d) => (
          <ListRow key={d.id} testId={`synthetic-row-${d.id}`}>
            <Table.Td>{d.id}</Table.Td>
            <Table.Td>
              <Badge
                color={d.status === "generated" ? "green" : d.status === "failed" ? "red" : "gray"}
              >
                {t(`syntheticDatasets.status_${d.status}`)}
              </Badge>
              {d.error && (
                <Text size="xs" c="red">
                  {d.error}
                </Text>
              )}
            </Table.Td>
            <Table.Td>×{d.scale}</Table.Td>
            <Table.Td>{d.tables.length}</Table.Td>
            <Table.Td>
              <Group gap={4}>
                <Button
                  data-changes="true"
                  size="xs"
                  loading={busy === `generate:${d.id}`}
                  onClick={() => act(`generate:${d.id}`, () => generateDataset(env, d.id))}
                  data-testid={`synthetic-generate-${d.id}`}
                >
                  {d.status === "generated"
                    ? t("syntheticDatasets.regenerate")
                    : t("syntheticDatasets.generate")}
                </Button>
                <Button
                  size="xs"
                  variant="light"
                  disabled={d.status !== "generated"}
                  onClick={() =>
                    fetchReport(env, d.id)
                      .then((rows) => setReport({ id: d.id, rows }))
                      .catch((e: Error) => setError(e.message))
                  }
                  data-testid={`synthetic-report-${d.id}`}
                >
                  {t("syntheticDatasets.report")}
                </Button>
                <Button
                  data-changes="true"
                  size="xs"
                  variant="default"
                  color="red"
                  loading={busy === `drop:${d.id}`}
                  onClick={() => act(`drop:${d.id}`, () => dropDataset(env, d.id))}
                  data-testid={`synthetic-drop-${d.id}`}
                >
                  {t("syntheticDatasets.drop")}
                </Button>
              </Group>
            </Table.Td>
          </ListRow>
        )}
      />

      {report && (
        <Stack gap={4} data-testid="synthetic-report">
          <Title order={5}>{t("syntheticDatasets.reportTitle", { dataset: report.id })}</Title>
          <Table fz="xs" withTableBorder>
            <Table.Thead>
              <Table.Tr>
                <Table.Th>{t("syntheticDatasets.colTable")}</Table.Th>
                <Table.Th>{t("syntheticDatasets.colColumn")}</Table.Th>
                <Table.Th>{t("syntheticDatasets.colMeasure")}</Table.Th>
                <Table.Th>{t("syntheticDatasets.colSource")}</Table.Th>
                <Table.Th>{t("syntheticDatasets.colSynthetic")}</Table.Th>
                <Table.Th>{t("syntheticDatasets.colDelta")}</Table.Th>
                <Table.Th>{t("syntheticDatasets.colNote")}</Table.Th>
              </Table.Tr>
            </Table.Thead>
            <Table.Tbody>
              {report.rows.map((r, i) => (
                <ListRow key={i}>
                  <Table.Td>{r.table}</Table.Td>
                  <Table.Td>{r.column ?? ""}</Table.Td>
                  <Table.Td>{measureLabel(r.measure)}</Table.Td>
                  <Table.Td>{num(r.source)}</Table.Td>
                  <Table.Td>{syntheticCell(r)}</Table.Td>
                  <Table.Td>{num(r.delta)}</Table.Td>
                  <Table.Td>{r.note ?? ""}</Table.Td>
                </ListRow>
              ))}
            </Table.Tbody>
          </Table>
        </Stack>
      )}

      <Title order={5}>{t("syntheticDatasets.defineTitle")}</Title>
      <FormLayout>
        <FormField size="medium">
          <TextInput
            label={t("syntheticDatasets.name")}
            value={name}
            onChange={(e) => setName(e.currentTarget.value)}
            data-testid="synthetic-name"
          />
        </FormField>
        <FormField
          size="short"
          docs="test-data/#generate-a-synthetic-dataset"
          help={t("syntheticDatasets.scaleHelp")}
        >
          <NumberInput
            label={t("syntheticDatasets.scale")}
            value={scale}
            min={0.001}
            decimalScale={3}
            onChange={(v) => setScale(Number(v))}
            data-testid="synthetic-scale"
          />
        </FormField>
        <FormField size="short">
          <NumberInput
            label={t("syntheticDatasets.seed")}
            value={seed}
            allowDecimal={false}
            onChange={(v) => setSeed(Number(v))}
            data-testid="synthetic-seed"
          />
        </FormField>
        <FormField size="medium">
          <Select
            label={t("syntheticDatasets.profileEnv")}
            data={envs}
            value={profileEnv}
            onChange={(v) => v && setProfileEnv(v)}
            allowDeselect={false}
            data-testid="synthetic-profile-env"
          />
        </FormField>
        {/* The tables the dataset generates: a list, a line of the form to itself. */}
        <FormField size="full">
          {runs.length === 0 ? (
            <Text size="sm" c="dimmed" data-testid="synthetic-no-runs">
              {t("syntheticDatasets.noRuns", { env: profileEnv })}
            </Text>
          ) : (
            <ListTable testId="synthetic-tables">
              <Table.Tbody>
                {runs.map((r) => {
                  const p = picked[r.tableId];
                  return (
                    <ListRow key={r.tableId}>
                      <Table.Td>
                        <Checkbox
                          label={r.tableName}
                          checked={p !== undefined}
                          onChange={(e) => {
                            const next = { ...picked };
                            if (e.currentTarget.checked)
                              next[r.tableId] = { runId: r.runs[0].runId, scale: null };
                            else delete next[r.tableId];
                            setPicked(next);
                          }}
                          data-testid={`synthetic-table-${r.tableName}`}
                        />
                      </Table.Td>
                      <Table.Td>
                        <Select
                          size="xs"
                          aria-label={t("syntheticDatasets.run")}
                          disabled={p === undefined}
                          data={r.runs.map((run) => ({
                            value: run.runId,
                            label: t("syntheticDatasets.runOption", {
                              time: new Date(run.runTime).toLocaleString(),
                              rows: run.rowCount ?? 0,
                            }),
                          }))}
                          value={p?.runId ?? r.runs[0].runId}
                          onChange={(v) =>
                            v &&
                            setPicked({
                              ...picked,
                              [r.tableId]: { ...picked[r.tableId], runId: v },
                            })
                          }
                        />
                      </Table.Td>
                      <Table.Td>
                        <NumberInput
                          size="xs"
                          aria-label={t("syntheticDatasets.tableScale")}
                          placeholder={t("syntheticDatasets.tableScalePlaceholder")}
                          disabled={p === undefined}
                          min={0.001}
                          decimalScale={3}
                          value={p?.scale ?? ""}
                          onChange={(v) =>
                            setPicked({
                              ...picked,
                              [r.tableId]: {
                                ...picked[r.tableId],
                                scale: v === "" ? null : Number(v),
                              },
                            })
                          }
                        />
                      </Table.Td>
                    </ListRow>
                  );
                })}
              </Table.Tbody>
            </ListTable>
          )}
        </FormField>
        {/* The two ticks together; the fields each one opens follow them. */}
        <FormChecks>
          <FormField
            size="short"
            docs="test-data/#differential-privacy"
            help={t("syntheticDatasets.privateHelp")}
          >
            <Checkbox
              label={t("syntheticDatasets.private")}
              checked={epsilon !== null}
              onChange={(e) => setEpsilon(e.currentTarget.checked ? 1 : null)}
              data-testid="synthetic-private"
            />
          </FormField>
          <FormField
            size="short"
            docs="test-data/#not-too-close-to-a-real-row"
            help={t("syntheticDatasets.closenessHelp")}
          >
            <Checkbox
              label={t("syntheticDatasets.closeness")}
              checked={closeness !== null}
              onChange={(e) =>
                setCloseness(e.currentTarget.checked ? { threshold: 0.5, draws: 3 } : null)
              }
              data-testid="synthetic-closeness"
            />
          </FormField>
        </FormChecks>
        {epsilon !== null && (
          <FormField size="short">
            <NumberInput
              label={t("syntheticDatasets.epsilon")}
              min={0.001}
              decimalScale={3}
              value={epsilon}
              onChange={(v) => setEpsilon(Number(v))}
              data-testid="synthetic-epsilon"
            />
          </FormField>
        )}
        {closeness !== null && (
          <>
            <FormField size="medium">
              <NumberInput
                label={t("syntheticDatasets.closenessThreshold")}
                min={0.01}
                decimalScale={2}
                value={closeness.threshold}
                onChange={(v) => setCloseness({ ...closeness, threshold: Number(v) })}
                data-testid="synthetic-closeness-threshold"
              />
            </FormField>
            <FormField size="short">
              <NumberInput
                label={t("syntheticDatasets.closenessDraws")}
                min={1}
                allowDecimal={false}
                value={closeness.draws}
                onChange={(v) => setCloseness({ ...closeness, draws: Number(v) })}
                data-testid="synthetic-closeness-draws"
              />
            </FormField>
          </>
        )}
        <DatasetConditions relationships={generated} value={conditions} onChange={setConditions} />
        <DatasetAssertions value={assertions} onChange={setAssertions} />
        <FormFooter
          onSave={define}
          saving={busy === "define"}
          saveProps={{
            "data-testid": "synthetic-define",
            disabled: name.trim() === "" || Object.keys(picked).length === 0,
          }}
        />
      </FormLayout>
    </Stack>
  );
}
