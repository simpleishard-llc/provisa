// Copyright (c) 2026 Kenneth Stott
// Canary: 3802e5bf-ff69-4812-969c-c883d28948eb
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useMemo, useState } from "react";
import { Text } from "@mantine/core";
import { useTranslation } from "react-i18next";
import { toResultRedirect } from "../../api/admin";
import { ResultRedirectNotice } from "../../components/ResultRedirectNotice";
import type { TableChoice } from "../../components/agent-widgets/pageValues";
import { HOVER_BAR_HOST } from "../../components/HoverBar";
import type { AgentResultValue } from "../../hooks/useMcpChat";
import { GridCommands } from "../sql/GridCommands";
import { ListPager } from "../../components/list/ListTable";
import { useListPage } from "../../components/list/useListSortGroup";
import { GroupRow, SortGroupLabel, ariaSort } from "../sql/SortGroupParts";
import { groupedItems, nextSorts, sortedRows, toggledIn, toggledKey } from "../sql/sortGroup";
import { redirectOf, rowsOf, type Rows } from "./answer";
import { formatCell } from "./bars";
import { NestedHead, NestedRowOf } from "../../components/nested/NestedRows";
import { flatRows, nestedTable, orderValue, rowKey } from "../../lib/nestedValues";

/** No order chosen: the rows as the answer gave them. */
const AS_GIVEN: Pick<TableChoice, "sorts" | "groupBy"> = { sorts: [], groupBy: [] };

export type MadeBy = Pick<
  NonNullable<AgentResultValue["made_by"]>,
  "statement" | "total_rows" | "truncated"
>;

interface Ordered {
  /** The query the rows came from, and whether they are only part of what it gave. */
  madeBy?: MadeBy;
  /** The order the reader left the table in. */
  kept?: TableChoice;
  onChoose?: (choice: TableChoice) => void;
}

/** A result: its rows as a table, where it was delivered to, or the document it is. */
export function ResultTable({ result, madeBy, kept, onChoose }: { result: unknown } & Ordered) {
  const { t } = useTranslation();
  const redirect = redirectOf(result);
  if (redirect) return <ResultRedirectNotice redirect={toResultRedirect(redirect)} />;
  const table = rowsOf(result);
  if (!table)
    return (
      <Text
        component="pre"
        size="xs"
        c="dimmed"
        className="nl-scroll"
        style={{ margin: 0, whiteSpace: "pre-wrap", wordBreak: "break-word" }}
      >
        {JSON.stringify(result, null, 2)}
      </Text>
    );
  if (!table.rows.length)
    return (
      <Text size="sm" c="dimmed" fs="italic">
        {t("nlPage.noRowsReturned")}
      </Text>
    );
  return <OrderedTable {...table} madeBy={madeBy} kept={kept} onChoose={onChoose} />;
}

/** The rows, sorted and grouped as the SQL results grid does it, a page at a time. A nested record
 *  is columns, and a list opens under its row, one file row per item. It has no
 *  filters: narrowing an answer is a follow-up question. */
function OrderedTable({ columns: given, rows, madeBy, kept, onChoose }: Rows & Ordered) {
  const { t } = useTranslation();
  const table = useMemo(() => nestedTable(given, rows), [given, rows]);
  const { columns, lists } = table;
  const of = columns.join("\n");
  const [chosen, setChosen] = useState(kept);
  const [collapsed, setCollapsed] = useState<ReadonlySet<string>>(new Set());
  // The order chosen is of these columns: other ones come as the answer gave them.
  const { sorts, groupBy } = chosen?.of === of ? chosen : AS_GIVEN;
  const choose = (change: Partial<TableChoice>) => {
    const next = { of, sorts, groupBy, ...change };
    setChosen(next);
    onChoose?.(next);
  };
  const ordered = useMemo(() => sortedRows(table.rows, sorts, orderValue), [table, sorts]);
  const items = useMemo(
    () => groupedItems(ordered, groupBy, collapsed, orderValue),
    [ordered, groupBy, collapsed],
  );
  const page = useListPage(items, "answer-table", { of: JSON.stringify([of, sorts, groupBy]) });
  return (
    <div>
      <div className={`${HOVER_BAR_HOST} results-grid-host nl-table`}>
        <GridCommands
          columns={columns}
          rows={ordered}
          flat={() => flatRows({ columns, rows: ordered, lists })}
          exportName="answer"
          provenance={
            madeBy?.statement
              ? [{ label: t("tablePreview.provStatement"), value: madeBy.statement }]
              : []
          }
          scope={
            madeBy?.truncated
              ? t("agents.partOfRows", { shown: rows.length, total: madeBy.total_rows })
              : t("sqlResultsPanel.provScopeAll")
          }
          sorts={sorts}
          groupBy={groupBy}
        />
        <div className="nl-scroll">
          <table className="data-table sql-results-table">
            <thead data-changes="false">
              <tr>
                <NestedHead lists={lists} />
                {columns.map((c) => (
                  <th
                    key={c}
                    className={sorts.some((s) => s.col === c) ? "col-sorted" : undefined}
                    aria-sort={ariaSort(sorts, c)}
                  >
                    <SortGroupLabel
                      col={c}
                      sorts={sorts}
                      onSort={(col) => choose({ sorts: nextSorts(sorts, col) })}
                      groupBy={groupBy}
                      onGroup={(col) => {
                        setCollapsed(new Set());
                        choose({ groupBy: toggledIn(groupBy, col) });
                      }}
                    />
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {page.rows.map((item) =>
                item.type === "group" ? (
                  <GroupRow
                    key={item.key}
                    group={item}
                    span={columns.length + (lists.size > 0 ? 1 : 0)}
                    collapsed={collapsed.has(item.key)}
                    onToggle={(key) => setCollapsed((held) => toggledKey(held, key))}
                  />
                ) : (
                  <NestedRowOf
                    key={rowKey(item.row)}
                    row={item.row}
                    columns={columns}
                    lists={lists}
                    draw={formatCell}
                  />
                ),
              )}
            </tbody>
          </table>
        </div>
      </div>
      <ListPager state={page.state} />
    </div>
  );
}
