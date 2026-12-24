// Copyright (c) 2026 Kenneth Stott
// Canary: 7f2d5ab0-c914-4e67-a3b8-05d6e1f7429c
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2450 (amended 2026-12-23): one record of an entity, read top down -- its golden record, the
// source records matched to it with what matched each, its lineage from those rows through the hub
// to each adopting domain's golden record, the records of other entities it is connected to, and,
// closed until asked for, the hub row's own fields. Every search for a record opens this one view:
// the entity panel's Records tab and the Map tab.

import { useMemo, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import type { TFunction } from "i18next";
import { useNavigate } from "react-router-dom";
import { Alert, List, Loader, Paper, Stack, Text } from "@mantine/core";
import type { HubGraph, HubRow } from "../../api/entityInstances";
import type {
  ColumnPlace,
  EntityRecord,
  GoldenValue,
  MatchEvidence,
  SourceRow,
} from "../../api/entityRecord";
import { EntityLink } from "../../components/EntityLink";
import { CollapsibleItem, Collapsibles } from "../../components/collapsible/Collapsible";
import { DetailFields, type DetailField } from "../../components/detail/DetailFields";
import { EntityInstanceGraph } from "../../components/entities/EntityInstanceGraph";
import { rowId } from "../../components/entities/instanceGraph";
import { recordLineage } from "../../components/entities/recordLineage";
import { PanelBody, PanelSection } from "../../components/list/PanelBody";
import { ProvisaGraph } from "../../components/provisa-graph/ProvisaGraph";
import { useAuth } from "../../context/AuthContext";
import { entityLink } from "../../lib/entityHref";
import { servedColumn, servedColumnName, servedTable } from "../../lib/servedNames";
import { AdoptGoldenRecords } from "./GoldenRecordsSection";
import type { OpenRecord } from "./useEntityRecord";

const SURVIVORSHIP = "survivorship:";

/** The rule that kept a value, as the entity's build names it. */
function ruleText(t: TFunction, reason: string): string {
  return reason.startsWith(SURVIVORSHIP)
    ? t(`entitiesPage.survivorship.${reason.slice(SURVIVORSHIP.length)}`)
    : t(`entityRecord.reason.${reason}`);
}

/** The columns ``places``, each a link to itself. */
function Places({ places }: { places: ColumnPlace[] }) {
  return places.map((p, i) => (
    <span key={`${p.table_id}.${p.column_name}`}>
      {i > 0 && ", "}
      <EntityLink kind="column" id={p.column_name} table={p.table_id}>
        {servedColumn(p)}
      </EntityLink>
    </span>
  ));
}

/** What a golden value is called: an identifier's kind, an attribute's name, else what it is. */
const goldenLabel = (t: TFunction, v: GoldenValue): string =>
  v.label === null ? t(`entityRecord.value.${v.role}`) : v.label;

function GoldenRecord({
  record,
  onAdopted,
}: {
  record: EntityRecord;
  onAdopted: () => Promise<void>;
}) {
  const { t } = useTranslation();
  const { golden } = record;
  // The golden columns in order, each with every value kept in it (a record's aliases).
  const byColumn = new Map<string, GoldenValue[]>();
  for (const v of golden.values) byColumn.set(v.column, [...(byColumn.get(v.column) ?? []), v]);
  const fields = [...byColumn].map(([column, values]): DetailField => ({
    label: goldenLabel(t, values[0]),
    testId: `entity-record-golden-${column}`,
    value: values.map((v) => (
      <div key={v.value}>
        {v.value}
        <Text fz="xs" c="dimmed">
          <Places places={v.sources} />
          {v.sources.length > 0 && v.reason !== null && " · "}
          {v.reason !== null && ruleText(t, v.reason)}
        </Text>
      </div>
    )),
  }));
  return (
    <PanelSection
      title={t("entityRecord.golden")}
      help={{ text: t("entityRecord.goldenHelp"), docs: "ontology/#golden-records" }}
      data-testid="entity-record-golden"
    >
      {record.display_name === null && (
        <Text fz="sm" c="dimmed" data-testid="entity-record-unnamed">
          {t(golden.name_withheld ? "entityRecord.nameWithheld" : "entityRecord.noName")}
        </Text>
      )}
      <DetailFields fields={fields} />
      {golden.views.length > 0 && (
        <Text fz="sm" data-testid="entity-record-adopted">
          {t("entityRecord.adoptedIn")}{" "}
          {golden.views.map((v, i) => (
            <span key={v.table_id}>
              {i > 0 && ", "}
              <EntityLink kind="table" id={v.table_id}>
                {`${v.domain_id}.${v.table_name}`}
              </EntityLink>
            </span>
          ))}
        </Text>
      )}
      {golden.views.length === 0 && golden.hidden_count === 0 && (
        <Text fz="sm" c="dimmed" data-testid="entity-record-not-adopted">
          {t("entitiesPage.goldenNone")}
        </Text>
      )}
      {golden.hidden_count > 0 && (
        <Text fz="xs" c="dimmed" data-testid="entity-record-golden-hidden">
          {t("entitiesPage.hiddenSources", { count: golden.hidden_count })}
        </Text>
      )}
      <AdoptGoldenRecords entity={record.entity} domains={golden.domains} onAdopted={onAdopted} />
    </PanelSection>
  );
}

/** What matched a source row, on one line: the match rule, what it matched in, and the score. */
function matchText(t: TFunction, { rung, key_space, score }: MatchEvidence): string {
  const rule = t(`entityRecord.rung.${rung}`);
  return t("entityRecord.match", {
    rule: key_space === null ? rule : t("entityRecord.ruleIn", { rule, space: key_space }),
    score: Number(score.toFixed(3)),
  });
}

function Evidence({ evidence }: { evidence: MatchEvidence }) {
  const { t } = useTranslation();
  const { alias, reference } = evidence;
  return (
    <>
      {matchText(t, evidence)}
      {alias !== null && (
        <Text fz="xs" c="dimmed" data-testid="entity-record-alias">
          {t(alias.stewards ? "entityRecord.stewardsAlias" : "entityRecord.alias", {
            alias: alias.alias,
            canonical: alias.canonical,
          })}{" "}
          <Places places={alias.sources} />
        </Text>
      )}
      {reference !== null && (
        <Text fz="xs" c="dimmed" data-testid="entity-record-reference">
          {t("entityRecord.reference", {
            golden: reference.golden_id,
            system: reference.system,
            key: reference.key_text,
          })}{" "}
          <EntityLink kind="table" id={reference.table_id}>
            {servedTable(reference)}
          </EntityLink>
        </Text>
      )}
    </>
  );
}

function SourceRecord({ row }: { row: SourceRow }) {
  const { t } = useTranslation();
  const keyed = new Set((row.key ?? []).map((k) => k.column_name));
  const fields: DetailField[] = [
    {
      label: t("entityRecord.system"),
      value: (
        <EntityLink kind="source" id={row.source_id}>
          {row.source_id}
        </EntityLink>
      ),
    },
    {
      label: t("entityRecord.table"),
      value: (
        <EntityLink kind="table" id={row.table_id}>
          {servedTable(row)}
        </EntityLink>
      ),
    },
    {
      label: t("entityRecord.key"),
      testId: "entity-record-source-key",
      value:
        row.key === null
          ? t("entityRecord.keyUnavailable")
          : row.key.map((k) => `${servedColumnName(k)} ${k.value}`).join(", "),
    },
    ...row.values
      .filter((v) => !keyed.has(v.column_name))
      .map((v) => ({ label: servedColumnName(v), value: v.value })),
    {
      label: t("entityRecord.matchedBy"),
      testId: "entity-record-source-match",
      value: <Evidence evidence={row.evidence} />,
    },
  ];
  return (
    <Paper withBorder p="xs" data-testid={`entity-record-source-${row.row}`}>
      <DetailFields fields={fields} />
    </Paper>
  );
}

function Lineage({ record }: { record: EntityRecord }) {
  const { t } = useTranslation();
  const { capabilities } = useAuth();
  const navigate = useNavigate();
  const graph = useMemo(
    () =>
      recordLineage(record, {
        match: (row) => matchText(t, row.evidence),
        unkeyed: t("entityRecord.keyUnavailable"),
      }),
    [record, t],
  );
  return (
    <PanelSection title={t("entityRecord.lineage")} data-testid="entity-record-lineage">
      <div style={{ height: 320, position: "relative" }}>
        <ProvisaGraph
          graph={graph}
          preset="flow"
          testId="entity-record-lineage-graph"
          ariaLabel={t("entityRecord.lineage")}
          exportName={`${record.entity}-record-lineage`}
          onNodeClick={(_id, data) => {
            const column = data("lineage");
            if (typeof column !== "string") return;
            const href = entityLink(capabilities, "lineage", column);
            if (href !== undefined) navigate(href);
          }}
        />
      </div>
      {record.golden.views.length > 0 && (
        <List size="sm">
          {record.golden.views.map((v) => (
            <List.Item key={v.table_id} data-testid={`entity-record-lineage-${v.table_id}`}>
              {t("entityRecord.columnLineage", { view: `${v.domain_id}.${v.table_name}` })}{" "}
              {v.columns.map((c, i) => (
                <span key={c.lineage}>
                  {i > 0 && ", "}
                  <EntityLink kind="lineage" id={c.lineage}>
                    {c.name}
                  </EntityLink>
                </span>
              ))}
            </List.Item>
          ))}
        </List>
      )}
    </PanelSection>
  );
}

/** The hub row's own fields: how the entity's build keeps the record, not what it is. */
function Details({ record }: { record: EntityRecord }) {
  const { t } = useTranslation();
  const { details } = record;
  const said = (v: boolean | null) =>
    v === null ? null : t(v ? "entityRecord.yes" : "entityRecord.no");
  const fields: DetailField[] = [
    { label: t("entityRecord.hubKey"), value: record.hub_key },
    { label: t("entityRecord.normName"), value: details.norm_name },
    { label: t("entityRecord.firstSeen"), value: details.first_seen },
    { label: t("entityRecord.lastSeen"), value: details.last_seen },
    { label: t("entityRecord.retired"), value: said(details.retired) },
    { label: t("entityRecord.excluded"), value: said(details.excluded) },
  ];
  return (
    <Collapsibles id="entities.record">
      <CollapsibleItem
        value="details"
        title={t("entityRecord.details")}
        controlTestId="entity-record-details-toggle"
        defaultOpen={false}
        mountWhenOpen
      >
        <DetailFields testId="entity-record-details" fields={fields} />
      </CollapsibleItem>
    </Collapsibles>
  );
}

export function RecordView({
  open: { record, problem, reload },
  graph,
  graphProblem,
  hrefOf,
  onMap,
}: {
  open: OpenRecord;
  /** The entity graph the record's related records are read from; null while it is read. */
  graph: HubGraph | null;
  graphProblem: string | null;
  /** The address of a related record's own view. */
  hrefOf: (row: HubRow) => string;
  /** Show an entity's place on the map. */
  onMap: (entity: string) => void;
}) {
  const { t } = useTranslation();
  // The same row while the record is: the graph is opened on it once.
  const root = useMemo(
    (): HubRow | null =>
      record === null
        ? null
        : { entity: record.entity, key: record.hub_key, name: record.display_name },
    [record],
  );
  if (problem !== null)
    return (
      <Alert color="yellow" data-testid="entity-record-problem">
        {problem}
      </Alert>
    );
  if (record === null || root === null)
    return <Loader size="sm" data-testid="entity-record-loading" />;
  let related: ReactNode = <Loader size="sm" />;
  if (graphProblem !== null)
    related = (
      <Alert color="red" data-testid="entity-record-related-problem">
        {graphProblem}
      </Alert>
    );
  else if (graph !== null)
    related = (
      <EntityInstanceGraph
        key={rowId(root)}
        graph={graph}
        root={root}
        onMap={onMap}
        hrefOf={hrefOf}
      />
    );
  return (
    <PanelBody data-testid="entity-record">
      <GoldenRecord record={record} onAdopted={reload} />
      <PanelSection title={t("entityRecord.sources")} data-testid="entity-record-sources">
        {record.sources.length === 0 ? (
          <Text fz="sm" c="dimmed">
            {t("entityRecord.noSources")}
          </Text>
        ) : (
          <Stack gap="xs">
            {record.sources.map((r) => (
              <SourceRecord key={r.row} row={r} />
            ))}
          </Stack>
        )}
      </PanelSection>
      <Lineage record={record} />
      <PanelSection title={t("entityRecord.related")} data-testid="entity-record-related">
        {related}
      </PanelSection>
      <Details record={record} />
    </PanelBody>
  );
}
