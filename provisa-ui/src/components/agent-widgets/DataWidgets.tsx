// Copyright (c) 2026 Kenneth Stott
// Canary: 4a92d7c1-3e58-4b06-8f1d-b7c05e2a9d63
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2465 (ONE CHART WIDGET, TWO SOURCES; A FILTER IS A PAGE VALUE): the data and action widgets of
// an agent's page. A number, chart or table with a source of its own reads it when the page opens,
// without a call to a model, with the page values as bound parameters and as the reader; it says
// when its data is from, and one that is refused says so in its place while the others load. A
// record and a graph draw an entity's record by the key a page value holds. A filter sets a page
// value; a button sends a question, asks the agent to run a command, or opens a page.

import { useEffect, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { Alert, Button, Loader, Paper, Stack, Text } from "@mantine/core";
import { useTranslation } from "react-i18next";
import type { AgentValue, WidgetRows, WidgetSource } from "../../api/agents";
import type { AgentResultValue } from "../../hooks/useMcpChat";
import { RelativeTime } from "../RelativeTime";
import { isNumber } from "../../pages/sql/sortGroup";
import { ResultTable } from "../../pages/nl/ResultTable";
import type { BlockProps } from "../../pages/agents/AgentBlocks";
import { readable } from "../../pages/agents/agentPage";
import { TypedValueInput } from "../../pages/agents/TypedValueInput";
import {
  chartKept,
  tableKept,
  boundValues,
  filtersOf,
  sourceDrawn,
  sourceOf,
  type PageFilter,
} from "./pageValues";
import { PartOfRows, RowsChart, type RowsResult } from "./RowsChart";
import "./agentWidgets.css";

/** What a source is called on the page: its label, else the result it opens, else the view, metric
 *  or entity it names. */
function titleOf(block: BlockProps["block"], source: WidgetSource): string | null {
  const label = block.parameters.label;
  if (typeof label === "string" && label.trim() !== "") return label;
  const { result } = block.parameters;
  if (typeof result === "string") return readable(result);
  return source.kind === "query" ? null : readable(source.name.split(".").at(-1)!);
}

/** The rows of the block's source with the page values now: read again whenever they change. */
function useOwnRows({ block, of }: BlockProps): {
  rows: WidgetRows | null;
  refused: string | null;
} {
  const at = of.page.layout.indexOf(block);
  const read = of.readRows;
  const values = JSON.stringify(of.values);
  const [held, setHeld] = useState<{
    for: string;
    rows: WidgetRows | null;
    refused: string | null;
  }>({ for: "", rows: null, refused: null });
  useEffect(() => {
    if (read === null) return;
    let live = true;
    read(at, JSON.parse(values) as Record<string, AgentValue>).then(
      (rows) => live && setHeld({ for: values, rows, refused: null }),
      (e: unknown) =>
        live &&
        setHeld({ for: values, rows: null, refused: e instanceof Error ? e.message : String(e) }),
    );
    return () => {
      live = false;
    };
  }, [read, at, values]);
  // What was read for other values is not shown as these.
  return held.for === values ? held : { rows: null, refused: null };
}

/** The rows a source gave, as a result of rows is drawn. */
function asResult(rows: WidgetRows): RowsResult {
  return {
    type: "rows",
    columns: rows.columns,
    value: rows.rows,
    made_by: {
      call: "own",
      tool: "run_sql",
      statement: rows.statement,
      command: null,
      total_rows: rows.total_rows,
      truncated: rows.truncated,
    },
  };
}

/** A data widget's card with a source of its own: when its data is from, its refusal in its place,
 *  or, in the live view beside the agent's form, what it reads. */
function OwnRowsCard({
  block,
  of,
  children,
}: BlockProps & {
  children: (result: RowsResult, controls: HTMLElement | null) => ReactNode;
}) {
  const { t } = useTranslation();
  const [controls, setControls] = useState<HTMLElement | null>(null);
  const source = sourceOf(block)!;
  const { rows, refused } = useOwnRows({ block, of });
  const title = titleOf(block, source);
  const testId = `agent-widget-${of.page.layout.indexOf(block)}`;
  let body: ReactNode;
  if (of.readRows === null)
    body = (
      <Text size="sm" c="dimmed">
        {source.kind === "query"
          ? t("agents.readsQuery")
          : t("agents.readsSource", { kind: t(`agents.source_${source.kind}`), name: source.name })}
      </Text>
    );
  else if (refused !== null)
    body = (
      <Alert color="yellow" data-testid={`${testId}-refused`}>
        {refused}
      </Alert>
    );
  else if (rows === null) body = <Loader size="sm" data-testid={`${testId}-loading`} />;
  else body = children(asResult(rows), controls);
  return (
    <Paper
      component="section"
      withBorder
      radius="md"
      p="md"
      className="agent-result"
      aria-label={title ?? t(`agents.widget_${block.widget}`)}
      data-testid={testId}
    >
      <div className="agent-widget__head">
        {title !== null && (
          <Text component="h3" fw={600} size="sm" m={0}>
            {title}
          </Text>
        )}
        {rows !== null && (
          <Text size="xs" c="dimmed" data-testid={`${testId}-at`}>
            {t("agents.dataFrom")} <RelativeTime value={rows.at} />
          </Text>
        )}
        <div ref={setControls} style={{ display: "contents" }} />
      </div>
      {body}
    </Paper>
  );
}

export function OwnChart(props: BlockProps) {
  return (
    <OwnRowsCard {...props}>
      {(r, controls) => (
        <RowsChart
          result={r}
          controls={controls}
          tableSwitch={props.block.parameters.table_switch === true}
          {...chartKept(props.of, props.block)}
        />
      )}
    </OwnRowsCard>
  );
}

export function OwnTable(props: BlockProps) {
  return (
    <OwnRowsCard {...props}>
      {(r) => (
        <>
          <ResultTable
            result={{ columns: r.columns, rows: r.value }}
            madeBy={r.made_by}
            {...tableKept(props.of, props.block)}
          />
          <PartOfRows result={r} />
        </>
      )}
    </OwnRowsCard>
  );
}

/** The figure a number shows: its column of the first row, else the first column holding a number
 *  (an exact decimal arrives as text). */
type Figured = { value: unknown } | { none: "row" | "number" } | { noColumn: string };
function figureOf(result: RowsResult, column: string): Figured {
  const first = result.value[0];
  if (first === undefined) return { none: "row" };
  if (column !== "") return column in first ? { value: first[column] } : { noColumn: column };
  const found = result.columns.find((c) => isNumber(first[c]));
  return found === undefined ? { none: "number" } : { value: first[found] };
}

function Figure({ result, column }: { result: AgentResultValue; column: string }) {
  const { t, i18n } = useTranslation();
  const figure = figureOf(result as RowsResult, column);
  if ("noColumn" in figure)
    return (
      <Alert color="yellow" data-testid="agent-number-no-column">
        {t("agents.noColumn", { column: figure.noColumn })}
      </Alert>
    );
  // A total over no rows is one row holding nothing.
  if ("none" in figure || figure.value === null || figure.value === undefined)
    return (
      <Text size="sm" c="dimmed" data-testid="agent-number-none">
        {t("agents.noFigure")}
      </Text>
    );
  const written = isNumber(figure.value)
    ? new Intl.NumberFormat(i18n.language).format(Number(figure.value))
    : String(figure.value);
  return (
    <Text fz={28} fw={700} lh={1.1} data-testid="agent-number">
      {written}
    </Text>
  );
}

/** One figure: of a result of the contract (in its card, ResultCard), or of a source of its own. */
export function NumberWidget(
  props: BlockProps & { inCard: (draw: (r: AgentResultValue) => ReactNode) => ReactNode },
) {
  const column = String(props.block.parameters.column ?? "");
  if (sourceDrawn(props.block, props.of.version) === null)
    return props.inCard((r) => <Figure result={r} column={column} />);
  return <OwnRowsCard {...props}>{(r) => <Figure result={r} column={column} />}</OwnRowsCard>;
}

/** A page value, set by the person; the data widgets read again with it. One a kept query binds
 *  always has a value, so it cannot be cleared. */
export function FilterWidget({ block, of }: BlockProps) {
  const filter = filtersOf([block])[0] as PageFilter;
  const value = of.values[filter.name];
  // A value set from elsewhere (a message, Reset) starts the field again from it.
  return <FilterField key={JSON.stringify(value)} filter={filter} value={value} of={of} />;
}

function FilterField({
  filter,
  value,
  of,
}: {
  filter: PageFilter;
  value: AgentValue;
  of: BlockProps["of"];
}) {
  const { t } = useTranslation();
  const label = filter.label !== "" ? filter.label : readable(filter.name);
  const bound = boundValues(of.page.layout).has(filter.name);
  const [draft, setDraft] = useState<AgentValue>(value);
  const [missing, setMissing] = useState(false);
  /** The page value set, so the widgets read once for it and not for each key. */
  const commit = (next: AgentValue) => {
    const given = next === "" ? null : next;
    setMissing(bound && given === null);
    if (bound && given === null) return;
    if (given !== value) of.onValue(filter.name, given);
  };
  // A pick is finished as it is made; a typed value when it is left or Enter is pressed.
  const picked = filter.type === "choice" || filter.type === "date";
  return (
    <Stack gap={4}>
      <TypedValueInput
        name={filter.name}
        label={label}
        type={filter.type}
        options={filter.options}
        value={draft}
        required={bound}
        saves={false}
        onChange={(next) => {
          setDraft(next);
          if (picked) commit(next);
        }}
        onDone={() => commit(draft)}
      />
      {missing && (
        <Text size="xs" c="red" data-testid={`agent-filter-${filter.name}-missing`}>
          {t("agents.valueNeeded")}
        </Text>
      )}
    </Stack>
  );
}

/** A button: sends its question, asks the agent to run its command (the person confirms it, as
 *  any command the chat proposes), or opens a page of Provisa. */
export function ButtonWidget({ block, of }: BlockProps) {
  const { t } = useTranslation();
  const label = String(block.parameters.label);
  const target = String(block.parameters.target);
  const does = block.parameters.does as "ask" | "command" | "open";
  if (does === "open")
    return (
      <Button component={Link} to={target} variant="light" data-testid="agent-button">
        {label}
      </Button>
    );
  const question = does === "ask" ? target : t("agents.runCommand", { command: target });
  return (
    <Stack gap={0} align="flex-start">
      <Button
        variant="light"
        disabled={of.held}
        onClick={() => of.onAsk(question)}
        data-testid="agent-button"
      >
        {label}
      </Button>
    </Stack>
  );
}
