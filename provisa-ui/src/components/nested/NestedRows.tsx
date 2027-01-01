// Copyright (c) 2026 Kenneth Stott
// Canary: 8ca89157-4320-44ca-b376-2a49655509a1
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A table row whose lists open under it, each as a subtable (REQ-2427): the GraphQL results table's,
// an answer's table's and the SQL results grid's. The rows are those of lib/nestedValues, whose records are columns already.

import { useMemo, useState, type ComponentProps, type ReactNode } from "react";
import { ActionIcon } from "@mantine/core";
import { ChevronDown, ChevronRight } from "lucide-react";
import { useTranslation } from "react-i18next";
import { columnLabel } from "../../lib/columnKeys";
import {
  labelIn,
  listTable,
  rowKey,
  type NestedRow,
  type NestedTable,
} from "../../lib/nestedValues";
import { ListPager } from "../list/ListTable";
import { useListPage } from "../list/useListSortGroup";
import "./nested-rows.css";

const holdsItems = (cell: unknown): cell is unknown[] => Array.isArray(cell) && cell.length > 0;

/** The header over the rows' opening arrows; none where no row can open. */
export function NestedHead({ lists }: Pick<NestedTable, "lists">) {
  return lists.size > 0 ? <th className="nested-toggle" aria-hidden /> : null;
}

/** A row and, once opened, its lists. Key it by `rowKey`, not its place: it holds whether it is
 *  open. */
export function NestedRowOf({
  row,
  columns,
  lists,
  draw,
  rowProps,
  cellProps,
}: {
  row: NestedRow;
  columns: string[];
  lists: ReadonlySet<string>;
  /** A value that is no list, as the table writes it in a column. */
  draw: (value: unknown, column: string) => ReactNode;
  /** What the table gives the row itself. */
  rowProps?: ComponentProps<"tr">;
  /** What the table gives a cell of its own. */
  cellProps?: (value: unknown) => ComponentProps<"td">;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const held = columns.filter((c) => holdsItems(row[c]));
  return (
    <>
      <tr {...rowProps}>
        {lists.size > 0 && (
          <td className="nested-toggle">
            {held.length > 0 && (
              <ActionIcon
                variant="transparent"
                size="xs"
                aria-label={open ? t("graphFrame.collapse") : t("graphFrame.expand")}
                aria-expanded={open}
                data-changes="false"
                data-testid="nested-toggle"
                onClick={() => setOpen(!open)}
              >
                {open ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
              </ActionIcon>
            )}
          </td>
        )}
        {columns.map((c) => {
          const cell = row[c];
          return (
            <td key={c} {...cellProps?.(cell)}>
              {Array.isArray(cell) ? (
                <span className="nested-count">
                  {t("sqlResultsPanel.rowCount", { count: cell.length })}
                </span>
              ) : (
                draw(cell, c)
              )}
            </td>
          );
        })}
      </tr>
      {open &&
        held.map((c) => (
          <tr key={c} className="nested-under">
            <td />
            <td colSpan={columns.length}>
              <Subtable path={c} items={row[c] as unknown[]} draw={draw} />
            </td>
          </tr>
        ))}
    </>
  );
}

function Subtable({
  path,
  items,
  draw,
}: {
  path: string;
  items: unknown[];
  draw: (value: unknown, column: string) => ReactNode;
}) {
  const { columns, rows, lists } = useMemo(() => listTable(path, items), [path, items]);
  const page = useListPage(rows, "nested");
  return (
    <div data-testid={`nested-${path}`}>
      <div className="nested-name">{columnLabel(path)}</div>
      <table className="nested-table">
        <thead>
          <tr>
            <NestedHead lists={lists} />
            {columns.map((c) => (
              <th key={c}>{labelIn(path, c)}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {page.rows.map((row) => (
            <NestedRowOf key={rowKey(row)} row={row} columns={columns} lists={lists} draw={draw} />
          ))}
        </tbody>
      </table>
      <ListPager state={page.state} />
    </div>
  );
}
