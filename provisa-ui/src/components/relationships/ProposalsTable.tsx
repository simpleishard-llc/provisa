// Copyright (c) 2026 Kenneth Stott
// Canary: 7c2e9a54-1d3b-4f86-b0a7-e5f48c6d2b19
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-413: a discovery run's result, one table: every proposal the run read, foreign key
// constraints and semantic ones together, the highest score first. A row's two decisions sit side
// by side at its start: the first box accepts it, the second marks it never to be suggested again;
// ticking one clears the other, and with neither it stays undecided. Edit is the row's action, in
// the actions column pinned at its end. A proposal that
// cannot be decided (it names no two compared columns, or repeats what is already there) is
// listed with why and has no box. One Apply says what it will do, with the counts. Each row
// shows its pair's values measured against each other and four numbers (REQ-413, amended
// 2026-11-28): Score, the hybrid of the other three, which orders the rows and ticks them; Key
// match, the measured value overlap; Confidence, the model's, empty where it gave none; Jev, empty
// where Jev gave none. A row scored by its key match alone, or a likely coincidence of two
// surrogate ids, never starts ticked. Nor does a row whose values failed their check against the
// data or were not checked: its Check, beside the Score, says which, with why on hover (amended
// 2026-12-23). The threshold rows start ticked from is the
// person's own, set here. The run's actions (New run, Apply) sit in one row above the table;
// the table scrolls under its pinned header row in the room the dialog leaves it (REQ-1587's
// pinned list header). A many-to-many pair (neither column a key) is accepted as a shared
// dimension: its row names the dimension, and Apply sends that name.
// The Score column carries the list's column filter, Score >= 10% when the results open, shown as
// a chip above the rows like any other filter; a line under them says how many it hides
// (REQ-413, amended 2026-11-18). Every other column has the list's column filter too, as the
// standard list gives its filterable columns: a number filter on the scores, a text filter (with
// its checklist of the values held) on the rest. Only the Score filter is kept for the next runs.

import { useMemo, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import {
  ActionIcon,
  Alert,
  Badge,
  Button,
  Checkbox,
  Group,
  NumberInput,
  Table,
  Text,
} from "@mantine/core";
import { Pencil, X } from "lucide-react";
import type { DiscoveryKind, RunProposal } from "../../api/admin";
import { FormField, FormFooter, FormLayout } from "../form/FormLayout";
import { BreakableName } from "../list/BreakableName";
import { ListActionsHead, ListHead, ListPager, ListRow, ListTable } from "../list/ListTable";
import type { ListSelection } from "../list/listSelection";
import { RowMenu } from "../list/RowMenu";
import { useListSortGroup, type ListColumn } from "../list/useListSortGroup";
import { ColumnFilterMenu } from "../../pages/sql/ColumnFilterMenu";
import { describeFilter } from "../../pages/sql/columnFilterLabel";
import {
  cellKey,
  matchesFilter,
  type ActiveFilter,
  type ColumnKind,
  type FilterSpec,
} from "../../pages/sql/columnFilter";
import { measureLines } from "./pairMeasure";
import type { ListedTable } from "../../types/admin";
import { Tip } from "../Tip";
import { ProposalEditDialog } from "./ProposalEditDialog";
import type { KeyEnd } from "./keySizes";
import { candidateName, keyColumns, tableRef, SHAPE_CODE } from "./relationship-types";
import { RelShapeBadge } from "./RelShape";
import type { RelationshipShape } from "../../types/admin";
import {
  keyMatchOnly,
  readyToAccept,
  scorePercent,
  type RunProposalsState,
} from "./useRunProposals";

interface ProposalsTableProps {
  state: RunProposalsState;
  tableDomainById: Record<string, string>;
  tableNameById: Record<string, string>;
  /** REQ-2192: each table's column names, offered where a proposal names no columns. */
  tableColumnsById: Record<string, string[]>;
  /** REQ-826: the tables as listed, whose key columns with no size the edit dialog gives one. */
  tables: ListedTable[];
  /** The dialog's New run, shown after Apply in the dialog's button bar. */
  newRun: ReactNode;
}

const percent = (confidence: number) => (confidence * 100).toFixed(0);
const NONE = new Set<string>();

/** A column the list filters: its kind, and the value its cell shows, which the filter is against. */
interface FilterCol {
  key: string;
  label: string;
  kind: ColumnKind;
  cell: (p: RunProposal) => string | number | null;
}

/** A column's checklist: the values the run's rows hold, as their cells show them. */
function valuesOf(rows: RunProposal[], col: FilterCol) {
  const counts = new Map<string, number>();
  for (const p of rows) {
    const k = cellKey(col.cell(p));
    counts.set(k, (counts.get(k) ?? 0) + 1);
  }
  const entries = [...counts.entries()].map(([value, count]) => ({ value, count }));
  return col.kind === "number"
    ? entries.sort((a, b) => Number(b.value) - Number(a.value))
    : entries.sort((a, b) => a.value.localeCompare(b.value));
}

/** REQ-1586: the relationship accepting a proposal makes: through the junction it names, through
 * a shared dimension where it is a many-to-many pair (neither column a key), else direct. */
function shapeOf(p: RunProposal): RelationshipShape {
  if (p.via) return "junction";
  return p.cardinality === "many-to-many" ? "shared_dimension" : "direct";
}

/** What the data said of a row (REQ-413), as its Check badge draws it. */
const CHECK_COLOR: Record<RunProposal["check"], string> = {
  passed: "green",
  failed: "red",
  not_checked: "gray",
};

/** What produced a candidate no values were compared for: the rule that proposed it, else the model. */
const UNMEASURED_RULE_KEY: Record<DiscoveryKind, string> = {
  foreign_keys: "proposalsTable.measure.ruleForeignKeys",
  key_names: "proposalsTable.measure.ruleKeyNames",
  semantics: "proposalsTable.measure.modelScore",
};

/** REQ-1586: the rule that found both legs of a junction suggestion. */
const JUNCTION_RULE_KEY: Record<DiscoveryKind, string> = {
  foreign_keys: "proposalsTable.measure.junction.foreign_keys",
  key_names: "proposalsTable.measure.junction.key_names",
  semantics: "proposalsTable.measure.junction.semantics",
};

export function ProposalsTable({
  state,
  tableDomainById,
  tableNameById,
  tableColumnsById,
  tables,
  newRun,
}: ProposalsTableProps) {
  const { t } = useTranslation();
  const proposals = useMemo(() => state.proposals ?? [], [state.proposals]);
  // The row whose edit dialog is open (REQ-2262).
  const [editing, setEditing] = useState<RunProposal | null>(null);

  const label = (tableId: number | null, column: string | null) => {
    if (tableId === null) return "";
    const domain = tableDomainById[tableId];
    const table = tableNameById[tableId] ?? String(tableId);
    const qualified = domain ? `${domain}.${table}` : table;
    // REQ-2192: a proposal naming no columns shows its table until its columns are supplied.
    // A key of several columns names each, in order.
    return column === null ? qualified : `${qualified}.${keyColumns(column).join(", ")}`;
  };
  const sourceLabel = (p: RunProposal) =>
    label(p.source_table_id, p.source_column ?? state.edits.get(p.id)?.source_column ?? null);
  const targetLabel = (p: RunProposal) =>
    label(p.target_table_id, p.target_column ?? state.edits.get(p.id)?.target_column ?? null);
  const ready = (p: RunProposal) => readyToAccept(p, state.edits.get(p.id));
  // REQ-2192: the two ends whose columns the edit dialog offers for a proposal naming none.
  const columnChoices = (p: RunProposal) =>
    p.needs_columns && p.source_table_id !== null && p.target_table_id !== null
      ? {
          source: {
            table: tableNameById[p.source_table_id],
            columns: tableColumnsById[p.source_table_id],
          },
          target: {
            table: tableNameById[p.target_table_id],
            columns: tableColumnsById[p.target_table_id],
          },
        }
      : null;
  // REQ-826: each table a proposal joins, with the columns it is keyed on there; a shared
  // dimension's is the view accepting it makes.
  const endsOf = (p: RunProposal): KeyEnd[] => {
    if (p.dimension) return [];
    const end = (tableId: number | null, ...columns: (string | null)[]) => {
      const table = tables.find((tb) => tb.id === tableId);
      return table
        ? [{ table: tableRef(table), columns: columns.filter((c) => c !== null).join(",") }]
        : [];
    };
    return [
      ...end(p.source_table_id, p.source_column),
      ...end(p.target_table_id, p.target_column),
      ...(p.via ? end(p.via.table_id, p.via.source_column, p.via.target_column) : []),
    ];
  };
  const nameOf = (p: RunProposal) =>
    p.dimension
      ? p.dimension.name
      : // REQ-2192: one naming no columns takes the name its source declared it by.
        p.needs_columns && p.suggested_name !== null
        ? p.suggested_name
        : p.source_table_id === null || p.target_table_id === null || p.source_column === null
          ? ""
          : candidateName(
              {
                id: p.id,
                source_table_id: p.source_table_id,
                target_table_id: p.target_table_id,
                source_column: p.source_column,
                target_column: p.target_column ?? "",
                cardinality: "many-to-one",
                confidence: p.score ?? 0,
                reasoning: "",
                suggested_name: p.suggested_name ?? undefined,
              },
              tableNameById,
            );

  // What accepting a many-to-many row does comes first: the cell shows three lines, and the
  // dimension's name must be among them.
  const note = (p: RunProposal) =>
    [
      p.dimension
        ? t(
            p.dimension.reused ? "proposalsTable.dimensionJoined" : "proposalsTable.dimensionMade",
            { name: p.dimension.name },
          )
        : "",
      p.decidable && !p.acceptable ? t("proposalsTable.twoDimensions") : "",
      p.needs_columns && !ready(p) ? t("proposalsTable.needsColumns") : "",
      p.reason === null
        ? ""
        : t(`proposalsTable.reason.${p.reason}`, {
            threshold: Math.round(state.keptAt * 100),
          }),
      p.reduced_information ? t("candidatesTable.reducedInformation") : "",
      p.admitted_on_key_values ? t("proposalsTable.admittedOnKeyValues") : "",
      // REQ-413 (amended 2026-11-28): why a row at the threshold is not ticked.
      p.likely_coincidence ? t("proposalsTable.likelyCoincidence") : "",
      !p.likely_coincidence && keyMatchOnly(p) ? t("proposalsTable.keyMatchOnly") : "",
    ]
      .filter(Boolean)
      .join(" ");
  // REQ-1586: a junction suggestion is two legs, each a junction column joining one end; its
  // Measured names both and the rule that found them, and reads its stored cardinality
  // (VIA_CARDINALITY) as each source row reaching many targets through the junction.
  const junctionLines = (p: RunProposal) => {
    if (!p.via || p.source_table_id === null || p.target_table_id === null) return [];
    const via = tableNameById[p.via.table_id];
    const source = tableNameById[p.source_table_id];
    const target = tableNameById[p.target_table_id];
    return [
      t(JUNCTION_RULE_KEY[p.kind], {
        table: via,
        sourceLeg: `${p.via.source_column} -> ${source}.${p.source_column}`,
        targetLeg: `${p.via.target_column} -> ${target}.${p.target_column}`,
      }),
      t("proposalsTable.measure.junction.reach", { source, target, table: via }),
    ];
  };
  // REQ-413 (amended 2026-12-23): why a row's check leaves it unticked: it failed, or it was not
  // checked, and why.
  const checkLines = (p: RunProposal) => {
    if (p.check === "passed") return [];
    if (p.check === "failed") return [t("proposalsTable.measure.failed")];
    const lines = [t("proposalsTable.measure.notChecked")];
    if (p.via) lines.push(t("proposalsTable.measure.junction.notChecked"));
    else if (p.measure === null && !p.needs_columns && p.reason !== "out_of_scope") {
      lines.push(t("proposalsTable.measure.underMeasured"));
    }
    return lines;
  };
  // What the data said of a row, or of a junction row, the two legs it rests on.
  const dataLines = (p: RunProposal) =>
    p.via ? junctionLines(p) : p.measure ? measureLines(p.measure, t) : [];
  // What the Check badge of a row that can be accepted says on hover.
  const checkReason = (p: RunProposal) => [...checkLines(p), ...dataLines(p)].join(" ");
  const measured = (p: RunProposal) =>
    (p.via
      ? dataLines(p)
      : [
          ...dataLines(p),
          p.source_table_id !== null && !p.measured ? t(UNMEASURED_RULE_KEY[p.kind]) : "",
        ]
    )
      .filter(Boolean)
      .join(" ");
  const reasoning = (p: RunProposal) =>
    p.source_table_id === null
      ? t("proposalsTable.asWritten", { answer: p.answer })
      : (p.reasoning ?? "");
  const whole = (v: number | null) => (v === null ? null : Number(percent(v)));

  // REQ-413 (amended 2026-11-28): the Score and the three numbers it combines; an empty cell is
  // a number not given, never 0.
  const filterCols: FilterCol[] = [
    { key: "score", label: t("proposalsTable.colScore"), kind: "number", cell: scorePercent },
    {
      key: "key_match",
      label: t("proposalsTable.colKeyMatch"),
      kind: "number",
      cell: (p) => whole(p.key_match),
    },
    {
      key: "confidence",
      label: t("proposalsTable.colConfidence"),
      kind: "number",
      cell: (p) => whole(p.confidence),
    },
    {
      key: "jev",
      label: t("proposalsTable.colJev"),
      kind: "number",
      cell: (p) => whole(p.scored),
    },
    {
      key: "source",
      label: t("candidatesTable.colSource"),
      kind: "text",
      cell: sourceLabel,
    },
    {
      key: "target",
      label: t("candidatesTable.colTarget"),
      kind: "text",
      cell: targetLabel,
    },
    {
      key: "cardinality",
      label: t("candidatesTable.colCardinality"),
      kind: "text",
      cell: (p) => p.cardinality,
    },
    // REQ-1586 (amended 2026-11-22): the relationship accepting the row makes.
    {
      key: "rel_type",
      label: t("relShape.label"),
      kind: "text",
      cell: (p) => SHAPE_CODE[shapeOf(p)],
    },
    { key: "measure", label: t("proposalsTable.colMeasure"), kind: "text", cell: measured },
    {
      key: "kind",
      label: t("proposalsTable.colKind"),
      kind: "text",
      cell: (p) => t(`proposalsTable.kind.${p.kind}`),
    },
    { key: "reasoning", label: t("proposalsTable.colReasoning"), kind: "text", cell: reasoning },
    { key: "note", label: t("proposalsTable.colNote"), kind: "text", cell: note },
  ];
  const columns: ListColumn<RunProposal>[] = filterCols.map((c) => ({
    key: c.key,
    label: c.label,
    // A proposal with no score sorts below every scored one.
    sortValue:
      c.kind === "number" ? (p) => (c.cell(p) as number | null) ?? -1 : (p) => c.cell(p) ?? "",
  }));

  // The filters on the columns other than Score, which the run's state keeps.
  const [filters, setFilters] = useState<Record<string, FilterSpec>>({});
  const setFilter = (key: string, spec: FilterSpec | null) => {
    if (key === "score") {
      state.setScoreFilter(spec);
      return;
    }
    setFilters((prev) => {
      const next = { ...prev };
      if (spec === null) delete next[key];
      else next[key] = spec;
      return next;
    });
  };
  const specOf = (key: string): FilterSpec | null =>
    key === "score" ? state.scoreFilter : (filters[key] ?? null);
  const active: (ActiveFilter & { key: string })[] = filterCols.flatMap((c) => {
    const spec = specOf(c.key);
    return spec === null ? [] : [{ key: c.key, col: c.label, kind: c.kind, spec }];
  });
  // Unsorted, the rows keep the order they were read in: the highest score first. Only the rows
  // every filter shows are listed.
  const listed = state.shown.filter((p) =>
    filterCols.every((c) => {
      const spec = c.key === "score" ? null : (filters[c.key] ?? null);
      return spec === null || matchesFilter(c.kind, spec, c.cell(p));
    }),
  );
  const sort = useListSortGroup(listed, columns, "discover-proposals");
  const hidden = proposals.length - listed.length;
  const listedIds = new Set(listed.map((p) => p.id));

  // Select-all and Accept act only on the rows the filters show.
  const acceptable = listed.filter(ready).map((p) => p.id);
  // The list's own selection column is the accept box.
  const selection: ListSelection = {
    selected: new Set(acceptable.filter((id) => state.accept.has(id)).map(String)),
    shown: acceptable.map(String),
    deleting: NONE,
    toggle: (key) => state.toggleAccept(Number(key)),
    toggleAll: () => state.toggleAcceptAll(acceptable),
    clear: () => undefined,
    markDeleting: () => undefined,
  };

  const chosen = (ids: ReadonlySet<number>) =>
    proposals.filter((p) => p.decidable && ids.has(p.id)).length;
  const accepting = listed.filter((p) => ready(p) && state.accept.has(p.id)).length;
  const marking = chosen(state.notAgain);
  const applyLabel =
    accepting > 0 && marking > 0
      ? t("proposalsTable.applyBoth", { accept: accepting, notAgain: marking })
      : accepting > 0
        ? t("proposalsTable.applyAccept", { count: accepting })
        : marking > 0
          ? t("proposalsTable.applyNotAgain", { count: marking })
          : t("proposalsTable.apply");

  return (
    <>
      {state.error && (
        <Alert color="red" mb="md" style={{ flexShrink: 0 }} data-testid="discover-proposals-error">
          {state.error}
        </Alert>
      )}
      {state.failures.length > 0 && (
        <Alert color="red" mb="md" style={{ flexShrink: 0 }} data-testid="discover-apply-failures">
          <Text fz="0.875rem">{t("proposalsTable.failed", { count: state.failures.length })}</Text>
          {state.failures.map(({ proposal, error }) => (
            <Text key={proposal.id} fz="0.875rem">
              {t("candidatesTable.failedOne", { name: nameOf(proposal), error })}
            </Text>
          ))}
        </Alert>
      )}
      {state.applied && (
        <Text c="var(--approve)" mb="md" fz="0.875rem" data-testid="discover-applied">
          {t("proposalsTable.applied", {
            accepted: state.applied.accepted,
            notAgain: state.applied.notAgain,
          })}
        </Text>
      )}
      <Group justify="space-between" align="center" mb="xs" wrap="nowrap">
        {proposals.length > 0 ? (
          <Group gap="md" align="flex-end" wrap="nowrap">
            <FormLayout style={{ flexShrink: 0 }}>
              <FormField size="short" hint={t("proposalsTable.thresholdHint")}>
                <NumberInput
                  label={t("proposalsTable.threshold")}
                  data-testid="discover-threshold"
                  value={Math.round(state.threshold * 100)}
                  onChange={(v) => {
                    if (typeof v === "number") state.setThreshold(v / 100);
                  }}
                  min={0}
                  max={100}
                  step={5}
                  suffix="%"
                  clampBehavior="strict"
                  allowDecimal={false}
                />
              </FormField>
            </FormLayout>
            <Text fz="sm" c="dimmed">
              {t("proposalsTable.intro")}
            </Text>
          </Group>
        ) : state.proposals !== null ? (
          <Text fz="sm" c="dimmed" data-testid="discover-no-proposals">
            {t("proposalsTable.none")}
          </Text>
        ) : (
          <span />
        )}
      </Group>
      {/* REQ-2277 rule 10: Apply and the dialog's other actions sit in its button bar. */}
      <FormFooter
        action={
          proposals.length > 0 && (
            <Button
              onClick={() => void state.apply(listedIds)}
              disabled={accepting + marking === 0}
              loading={state.applying}
              data-testid="discover-apply"
            >
              {applyLabel}
            </Button>
          )
        }
      >
        {newRun}
      </FormFooter>
      {proposals.length > 0 && active.length > 0 && (
        <Group gap="xs" mb="xs" data-testid="discover-filter-chips">
          {active.map((f) => (
            <Badge
              key={f.key}
              size="md"
              variant="light"
              tt="none"
              data-testid={`discover-filter-chip-${f.key}`}
              rightSection={
                <ActionIcon
                  size="xs"
                  variant="transparent"
                  aria-label={t("columnFilter.removeFilter", { column: f.col })}
                  data-testid={`discover-filter-chip-remove-${f.key}`}
                  // Only the score filter is kept for the person; another is this list's own.
                  data-changes={f.key === "score" ? "true" : "false"}
                  onClick={() => setFilter(f.key, null)}
                >
                  <X size={11} />
                </ActionIcon>
              }
            >
              {describeFilter(t, f)}
            </Badge>
          ))}
        </Group>
      )}
      {proposals.length > 0 && (
        // The list's pinned header (REQ-1587): the rows scroll beneath it in the height the
        // dialog leaves, and sideways where the columns cannot fit.
        <div className="page-sticky-head" data-testid="discover-proposals-scroll">
          <ListTable
            testId="discover-proposals"
            minWidth={1100}
            style={{ width: "100%" }}
            selection={selection}
          >
            <ListHead
              sortGroup={sort}
              columns={[
                // The two decisions sit together at the row's start: the list's own box accepts,
                // this one marks the row never to be suggested again.
                <span key="not-again" data-testid="discover-col-not-again">
                  {t("proposalsTable.colNotAgain")}
                </span>,
                ...filterCols.map((c) => ({
                  col: c.key,
                  filter: (
                    <ColumnFilterMenu
                      col={c.label}
                      kind={c.kind}
                      current={specOf(c.key)}
                      values={valuesOf(proposals, c)}
                      valuesFromPage={false}
                      rowsHeld={proposals.length}
                      onApply={(spec) => setFilter(c.key, spec)}
                    />
                  ),
                })),
                // The row's actions, pinned at its end as a list's actions are: where the list is
                // wider than the dialog it scrolls under this column, which is never cut.
                <ListActionsHead key="actions" />,
              ]}
            />
            <Table.Tbody>
              {sort.paged.map((item) => {
                if (item.type !== "row") return null;
                const p = item.row;
                const name = nameOf(p);
                return (
                  <ListRow
                    key={p.id}
                    testId={`proposal-${p.id}`}
                    itemKey={ready(p) ? p.id : undefined}
                  >
                    <Table.Td>
                      {p.decidable && (
                        <Checkbox
                          size="xs"
                          aria-label={t("proposalsTable.notAgainAria", { name })}
                          data-testid={`proposal-not-again-${p.id}`}
                          checked={state.notAgain.has(p.id)}
                          onChange={() => state.toggleNotAgain(p.id)}
                        />
                      )}
                    </Table.Td>
                    <Table.Td data-testid={`proposal-score-${p.id}`}>
                      <Group gap={6} wrap="nowrap">
                        {p.score === null ? "" : `${percent(p.score)}%`}
                        {p.acceptable && (
                          <Tip text={checkReason(p)}>
                            <Badge
                              size="xs"
                              color={CHECK_COLOR[p.check]}
                              variant="light"
                              tabIndex={0}
                              style={{ flexShrink: 0 }}
                              data-testid={`proposal-check-${p.id}`}
                            >
                              {t(`proposalsTable.check.${p.check}`)}
                            </Badge>
                          </Tip>
                        )}
                      </Group>
                    </Table.Td>
                    <Table.Td data-testid={`proposal-key-match-${p.id}`}>
                      {p.key_match === null ? "" : `${percent(p.key_match)}%`}
                    </Table.Td>
                    <Table.Td data-testid={`proposal-model-${p.id}`}>
                      {p.confidence === null ? "" : `${percent(p.confidence)}%`}
                    </Table.Td>
                    <Table.Td data-testid={`proposal-jev-${p.id}`}>
                      {p.scored === null ? "" : `${percent(p.scored)}%`}
                    </Table.Td>
                    <Table.Td>
                      <BreakableName name={sourceLabel(p)} />
                    </Table.Td>
                    <Table.Td>
                      <BreakableName name={targetLabel(p)} />
                    </Table.Td>
                    <Table.Td data-testid={`proposal-cardinality-${p.id}`}>
                      {state.edits.get(p.id)?.cardinality ?? p.cardinality ?? ""}
                    </Table.Td>
                    <Table.Td data-testid={`proposal-rel-type-${p.id}`}>
                      {/* REQ-1586: a junction row names its junction in the cell, not only in
                          the badge's tip. */}
                      <Group gap={4} wrap="nowrap">
                        <RelShapeBadge
                          shape={shapeOf(p)}
                          table={
                            p.via ? tableNameById[p.via.table_id] : (p.dimension?.name ?? null)
                          }
                        />
                        {p.via && <BreakableName name={tableNameById[p.via.table_id]} />}
                      </Group>
                    </Table.Td>
                    <Table.Td data-testid={`proposal-measure-${p.id}`}>{measured(p)}</Table.Td>
                    <Table.Td>{t(`proposalsTable.kind.${p.kind}`)}</Table.Td>
                    <Table.Td>{reasoning(p)}</Table.Td>
                    <Table.Td>{note(p)}</Table.Td>
                    <RowMenu
                      name={name}
                      testId={`proposal-menu-${p.id}`}
                      actions={
                        p.acceptable
                          ? [
                              {
                                id: "edit",
                                label: t("proposalsTable.edit"),
                                icon: <Pencil size={14} />,
                                testId: `proposal-edit-${p.id}`,
                                onSelect: () => setEditing(p),
                              },
                            ]
                          : []
                      }
                    />
                  </ListRow>
                );
              })}
            </Table.Tbody>
          </ListTable>
          <ListPager state={sort} />
        </div>
      )}
      {editing && (
        <ProposalEditDialog
          name={nameOf(editing)}
          // A junction or shared-dimension row's cardinality is fixed by what accepting makes.
          cardinality={editing.via || editing.dimension ? null : editing.cardinality}
          columns={columnChoices(editing)}
          tables={tables}
          ends={endsOf(editing)}
          edit={state.edits.get(editing.id)}
          onSave={(edit) => {
            state.setEdit(editing.id, edit);
            // REQ-2192: a row naming no columns is ticked once its columns are supplied.
            if (editing.needs_columns && edit?.source_column && !state.accept.has(editing.id)) {
              state.toggleAccept(editing.id);
            }
          }}
          onClose={() => setEditing(null)}
        />
      )}
      {proposals.length > 0 && active.length > 0 && (
        <Text fz="sm" c="dimmed" mt="xs" data-testid="discover-filter-hidden">
          {t("proposalsTable.hiddenByFilter", { count: hidden })}
        </Text>
      )}
    </>
  );
}
