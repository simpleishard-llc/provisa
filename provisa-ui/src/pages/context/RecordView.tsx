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
// the entity panel's Records tab. (Amended 2026-12-24) The golden record and the
// source records are each a table, which scrolls inside its section and cuts no text.

import { useMemo, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import type { TFunction } from "i18next";
import { useNavigate } from "react-router-dom";
import { Alert, Group, List, Loader, Table, Text } from "@mantine/core";
import type { HubGraph, HubRow } from "../../api/entityInstances";
import type {
  ColumnPlace,
  EntityRecord,
  GoldenValue,
  MatchEvidence,
  SourceRow,
  Spelling,
} from "../../api/entityRecord";
import { EntityLink } from "../../components/EntityLink";
import { CollapsibleItem, Collapsibles } from "../../components/collapsible/Collapsible";
import { RowToggle } from "../../components/collapsible/RowToggle";
import { DetailFields, type DetailField } from "../../components/detail/DetailFields";
import { EntityInstanceGraph } from "../../components/entities/EntityInstanceGraph";
import { rowId } from "../../components/entities/instanceGraph";
import { recordLineage } from "../../components/entities/recordLineage";
import { BreakableName } from "../../components/list/BreakableName";
import { LIST_CUT_MIN_CHARS } from "../../components/list/listCellLimits";
import {
  ListDetail,
  ListExpandRow,
  ListHead,
  ListPager,
  ListRow,
  ListTable,
} from "../../components/list/ListTable";
import { PanelBody, PanelSection } from "../../components/list/PanelBody";
import { useListPage } from "../../components/list/useListSortGroup";
import { ProvisaGraph } from "../../components/provisa-graph/ProvisaGraph";
import { useAuth } from "../../context/AuthContext";
import { entityLink } from "../../lib/entityHref";
import { servedColumn, servedColumnName, servedTable } from "../../lib/servedNames";
import { AdoptGoldenRecords } from "./GoldenRecordsSection";
import type { OpenRecord } from "./useEntityRecord";
import { TextHandlingLink } from "./textSource";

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
        <BreakableName name={servedColumn(p)} />
      </EntityLink>
    </span>
  ));
}

/** The narrowest either table is drawn: in a panel narrower than this it scrolls sideways. */
const TABLE_MIN_WIDTH = 480;

/** A cell shown whole, on as many lines as its column needs, but never one word to a line. The list
 * cuts a cell that holds plain text alone, which this is not. */
function Lines({ children }: { children: ReactNode }) {
  return <div style={{ minWidth: "var(--list-cut-min)" }}>{children}</div>;
}

/** A value shown whole. A long one may break anywhere, so one with no space in it does not hold its
 * column wide; a short one keeps its words. */
function Whole({ text }: { text: string }) {
  if (text.length <= LIST_CUT_MIN_CHARS) return <div>{text}</div>;
  return (
    <Lines>
      <span style={{ overflowWrap: "anywhere" }}>{text}</span>
    </Lines>
  );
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
  // REQ-2367: a line per kept value, drawn a page at a time.
  const lines = [...byColumn.values()].flatMap((values) =>
    values.map((v, i) => ({ v, leads: i === 0 })),
  );
  const page = useListPage(lines, "entity-record-golden", {
    of: `${record.entity}.${record.hub_key}`,
  });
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
      {golden.values.length > 0 && (
        <div>
          <div className="card-table-scroll">
            <ListTable testId="entity-record-golden-table" minWidth={TABLE_MIN_WIDTH}>
              <ListHead
                columns={[
                  t("entityRecord.value.attribute"),
                  t("entityRecord.keptValue"),
                  t("entityRecord.source"),
                  t("entityRecord.whyKept"),
                ]}
              />
              <Table.Tbody>
                {page.rows.map(({ v, leads }, at) => (
                  <ListRow
                    key={`${v.column}.${v.value}`}
                    testId={`entity-record-golden-${v.column}`}
                  >
                    {/* An attribute with several kept values names itself on its first line, and
                        on the first line of a page it runs on to. */}
                    <Table.Td>{(leads || at === 0) && <Whole text={goldenLabel(t, v)} />}</Table.Td>
                    {/* A long value asks for no more width than the list's cap, and wraps in it. */}
                    <Table.Td className="list-capped">
                      <Whole text={v.value} />
                    </Table.Td>
                    <Table.Td>
                      <Lines>
                        <Places places={v.sources} />
                      </Lines>
                    </Table.Td>
                    <Table.Td>
                      <Lines>
                        {v.reason === null ? t("detailFields.empty") : ruleText(t, v.reason)}
                      </Lines>
                    </Table.Td>
                  </ListRow>
                ))}
              </Table.Tbody>
            </ListTable>
          </div>
          <ListPager state={page.state} />
        </div>
      )}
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
      <AdoptGoldenRecords
        entity={record.entity}
        domains={golden.domains}
        requestDomains={golden.request_domains}
        onAdopted={onAdopted}
      />
    </PanelSection>
  );
}

/** What matched a source row, on one line: the match rule, what it matched in, and the score. */
function matchText(t: TFunction, { rule, key_space, score }: MatchEvidence): string {
  const named = t(`entityRecord.rule.${rule}`);
  return t("entityRecord.match", {
    rule: key_space === null ? named : t("entityRecord.ruleIn", { rule: named, space: key_space }),
    score: Number(score.toFixed(3)),
  });
}

/** The most places a matched value's equals are told in; the rest are counted. */
const EQUALS_SHOWN = 5;

/** The spellings of `held`'s equals that a row other than the one belonging by `own` holds. */
function equalsOf(spellings: Spelling[], own: number[], held: Spelling): Spelling[] {
  if (held.equals === null) return [];
  return spellings.filter((s, i) => s.equals === held.equals && s.rows > (own.includes(i) ? 1 : 0));
}

/** REQ-2375: a value a source row was matched by, and the other columns holding its equal. */
function Matched({ matched, also }: { matched: Spelling; also: Spelling[] }) {
  const { t } = useTranslation();
  const more = also.length - EQUALS_SHOWN;
  return (
    <Text fz="xs" c="dimmed" component="div" data-testid="entity-record-evidence">
      <span style={{ overflowWrap: "anywhere" }}>
        {t("entityRecord.heldIn", { value: matched.value })}
      </span>{" "}
      <Places places={[matched]} />
      {also.slice(0, EQUALS_SHOWN).map((a) => (
        <div key={`${a.table_id}.${a.column_name}.${a.value}`}>
          <span style={{ overflowWrap: "anywhere" }}>
            {t("entityRecord.equalTo", { value: a.value })}
          </span>{" "}
          <Places places={[a]} />
        </div>
      ))}
      {more > 0 && <div>{t("entityRecord.equalsMore", { n: more })}</div>}
    </Text>
  );
}

function Evidence({ evidence, spellings }: { evidence: MatchEvidence; spellings: Spelling[] }) {
  const { t } = useTranslation();
  const { alias, reference } = evidence;
  return (
    <>
      {matchText(t, evidence)}
      {evidence.values.map((i) => (
        <Matched
          key={i}
          matched={spellings[i]}
          also={equalsOf(spellings, evidence.values, spellings[i])}
        />
      ))}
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
            master: reference.master_id,
            keys: reference.keys,
          })}{" "}
          <EntityLink kind="table" id={reference.table_id}>
            {servedTable(reference)}
          </EntityLink>
        </Text>
      )}
    </>
  );
}

/** One source record's line, and under it, once opened, the record's own values. */
function SourceRecord({
  row,
  spellings,
  only,
}: {
  row: SourceRow;
  spellings: Spelling[];
  only: boolean;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(only);
  const key =
    row.key === null
      ? t("entityRecord.keyUnavailable")
      : row.key.map((k) => `${servedColumnName(k)} ${k.value}`).join(", ");
  const toggle = () => setOpen((was) => !was);
  return (
    <>
      <ListRow testId={`entity-record-source-${row.row}`} onClick={toggle}>
        <Table.Td>
          <Group gap={4} wrap="nowrap">
            {/* The chevron's press is its own, not the line's too. */}
            <span role="presentation" onClick={(e) => e.stopPropagation()}>
              <RowToggle
                open={open}
                label={t("entityRecord.valuesOf", { table: servedTable(row), key })}
                onToggle={toggle}
                testId={`entity-record-source-toggle-${row.row}`}
              />
            </span>
            <div>
              <EntityLink kind="source" id={row.source_id}>
                {row.source_id}
              </EntityLink>
            </div>
          </Group>
        </Table.Td>
        <Table.Td>
          <Lines>
            <EntityLink kind="table" id={row.table_id}>
              <BreakableName name={servedTable(row)} />
            </EntityLink>
          </Lines>
        </Table.Td>
        <Table.Td data-testid="entity-record-source-key">
          <Whole text={key} />
        </Table.Td>
        <Table.Td data-testid="entity-record-source-match">
          <Lines>
            <Evidence evidence={row.evidence} spellings={spellings} />
          </Lines>
        </Table.Td>
      </ListRow>
      {open && (
        <ListExpandRow colSpan={4} contained testId={`entity-record-source-values-${row.row}`}>
          <ListDetail>
            <DetailFields
              fields={row.values.map((v) => ({ label: servedColumnName(v), value: v.value }))}
            />
          </ListDetail>
        </ListExpandRow>
      )}
    </>
  );
}

function SourceRecords({ record }: { record: EntityRecord }) {
  const { t } = useTranslation();
  const { sources, spellings } = record;
  // REQ-2367: a record matched from many source records draws one page of them.
  const page = useListPage(sources, "entity-record-sources", {
    of: `${record.entity}.${record.hub_key}`,
  });
  return (
    <PanelSection title={t("entityRecord.sources")} data-testid="entity-record-sources">
      {sources.length === 0 ? (
        <Text fz="sm" c="dimmed">
          {t("entityRecord.noSources")}
        </Text>
      ) : (
        <div>
          <div className="card-table-scroll">
            <ListTable testId="entity-record-sources-table" minWidth={TABLE_MIN_WIDTH}>
              <ListHead
                columns={[
                  t("entityRecord.system"),
                  t("entityRecord.table"),
                  t("entityRecord.key"),
                  t("entityRecord.matchedBy"),
                ]}
              />
              <Table.Tbody>
                {page.rows.map((r) => (
                  <SourceRecord
                    key={r.row}
                    row={r}
                    spellings={spellings}
                    only={sources.length === 1}
                  />
                ))}
              </Table.Tbody>
            </ListTable>
          </div>
          <ListPager state={page.state} />
        </div>
      )}
    </PanelSection>
  );
}

/** REQ-2281 (amended 2026-12-27, ONE KIND OF ENTITY): where scanned text names the record. */
function Mentions({ record }: { record: EntityRecord }) {
  const { t } = useTranslation();
  const { mentions, text_type } = record;
  const page = useListPage(mentions, "entity-record-mentions", {
    of: `${record.entity}.${record.hub_key}`,
  });
  return (
    <PanelSection title={t("entityRecord.mentions")} data-testid="entity-record-mentions">
      {text_type !== null && (
        <Text fz="sm">
          <TextHandlingLink testId="entity-record-text-handling" />
        </Text>
      )}
      {mentions.length === 0 ? (
        <Text fz="sm" c="dimmed">
          {t("entityRecord.noMentions")}
        </Text>
      ) : (
        <div>
          <div className="card-table-scroll">
            <ListTable testId="entity-record-mentions-table" minWidth={TABLE_MIN_WIDTH}>
              <ListHead
                columns={[
                  t("entityRecord.table"),
                  t("entityRecord.column"),
                  t("entityRecord.text"),
                  t("entityRecord.score"),
                ]}
              />
              <Table.Tbody>
                {page.rows.map((m, at) => (
                  <ListRow
                    key={`${m.table_id}.${m.column_name}.${at}`}
                    testId={`entity-record-mention-${at}`}
                  >
                    <Table.Td>
                      <Lines>
                        <EntityLink kind="table" id={m.table_id}>
                          <BreakableName name={servedTable(m)} />
                        </EntityLink>
                      </Lines>
                    </Table.Td>
                    <Table.Td>
                      <Lines>{servedColumnName(m)}</Lines>
                    </Table.Td>
                    <Table.Td className="list-capped">
                      <Whole text={m.text} />
                    </Table.Td>
                    <Table.Td>{Number(m.score.toFixed(3))}</Table.Td>
                  </ListRow>
                ))}
              </Table.Tbody>
            </ListTable>
          </div>
          <ListPager state={page.state} />
        </div>
      )}
    </PanelSection>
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
  // A record named in text alone has no source record, and so no lineage from one.
  const textOnly = record.sources.length === 0 && record.text_type !== null;
  return (
    <PanelBody data-testid="entity-record">
      <GoldenRecord record={record} onAdopted={reload} />
      {!textOnly && <SourceRecords record={record} />}
      {(record.mentions.length > 0 || record.text_type !== null) && <Mentions record={record} />}
      {!textOnly && <Lineage record={record} />}
      <PanelSection title={t("entityRecord.related")} data-testid="entity-record-related">
        {related}
      </PanelSection>
      <Details record={record} />
    </PanelBody>
  );
}
