// Copyright (c) 2026 Kenneth Stott
// Canary: 91d3b7e4-6c2a-4f18-b5a0-e7c4d9f2a613
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { ReactNode } from "react";
import { Table } from "@mantine/core";
import {
  ListEmpty,
  ListHead,
  ListItems,
  ListPager,
  ListTable,
  type ListLabelCol,
  type ListSortCol,
} from "./ListTable";
import type { ListSelection } from "./listSelection";
import { useListSortGroup, type ListColumn } from "./useListSortGroup";

/**
 * REQ-1940: a complete list — header with sort/group controls, grouped rows, empty state — for
 * pages that hand over their rows and per-row markup and own nothing else. It holds the sort and
 * group state, so it can sit anywhere in a page's JSX. REQ-2367: it draws one page of rows and its pager.
 */
export interface SortGroupTableProps<T> {
  rows: T[];
  columns: ListColumn<T>[];
  /** One entry per `<th>`: `{ col }` for a declared column, a node for a static header. */
  headers: Array<ReactNode | ListSortCol | ListLabelCol>;
  colSpan: number;
  rowKey: (row: T) => string | number;
  /** One item row (and its detail row, if any). */
  render: (row: T) => ReactNode;
  testPrefix: string;
  testId?: string;
  minWidth?: number;
  empty?: ReactNode;
  emptyTestId?: string;
  initialSortCol?: string;
  /** REQ-2240: the rows can be selected (`useListSelection`). */
  selection?: ListSelection;
}

export function SortGroupTable<T>({
  rows,
  columns,
  headers,
  colSpan,
  rowKey,
  render,
  testPrefix,
  testId,
  minWidth,
  empty,
  emptyTestId,
  initialSortCol,
  selection,
}: SortGroupTableProps<T>) {
  const state = useListSortGroup(rows, columns, testPrefix, initialSortCol ?? null);
  return (
    <>
      <ListTable testId={testId} minWidth={minWidth} selection={selection}>
        <ListHead sortGroup={state} columns={headers} />
        <Table.Tbody>
          {rows.length === 0 && empty !== undefined && (
            <ListEmpty colSpan={colSpan} testId={emptyTestId}>
              {empty}
            </ListEmpty>
          )}
          <ListItems state={state} colSpan={colSpan} rowKey={rowKey} render={render} />
        </Table.Tbody>
      </ListTable>
      <ListPager state={state} />
    </>
  );
}
