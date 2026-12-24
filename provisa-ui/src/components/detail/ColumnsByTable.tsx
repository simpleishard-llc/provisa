// Copyright (c) 2026 Kenneth Stott
// Canary: 277ead82-c9ce-47ee-bd1e-7fd238e31256
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useMemo, useRef, useState, type ReactNode } from "react";
import { Trans, useTranslation } from "react-i18next";
import { ActionIcon, Stack, Text } from "@mantine/core";
import { ChevronDown, ChevronRight } from "lucide-react";
import { matchesSearch, searchItems } from "../../lib/searchItems";
import { FilterInput } from "../admin/FilterInput";
import { EntityLink } from "../EntityLink";
import { EmptyState } from "../list/EmptyState";
import { useCut } from "../list/useCut";
import { Tip } from "../Tip";
import { COLUMNS_MAX_HEIGHT, COLUMNS_ROW_HEIGHT } from "./columnsByTableSize";
import "./ColumnsByTable.css";

/** One column of the list, with what the list says of it. */
export interface ListedColumn {
  tableId: number;
  /** The table's name, as the panel names it. */
  table: string;
  column: string;
  /** The role the column is restricted to. */
  role?: string;
  /** The source the table is of, named beside the table. */
  source?: string;
}

interface TableEntry {
  id: number;
  name: string;
  source?: string;
  /** The columns the search keeps: all of them with no search. */
  columns: ListedColumn[];
  /** How many columns the table has in the list, whatever the search. */
  total: number;
  roles: string[];
  /** The search found one of the columns by the column's own name. */
  byColumn: boolean;
}

type Row = { table: TableEntry; column: ListedColumn | null };

/** The rows drawn above and below the ones in view, so a scroll or a Tab finds the next one there. */
const OVERSCAN = 6;

/** The columns' tables, in the order the columns come in, narrowed to the search. */
function tablesOf(columns: readonly ListedColumn[], query: string): TableEntry[] {
  const search = searchItems(query);
  const tables = new Map<number, TableEntry>();
  for (const c of columns) {
    let table = tables.get(c.tableId);
    if (table === undefined) {
      table = {
        id: c.tableId,
        name: c.table,
        source: c.source,
        columns: [],
        total: 0,
        roles: [],
        byColumn: false,
      };
      tables.set(c.tableId, table);
    }
    table.total += 1;
    if (c.role !== undefined && !table.roles.includes(c.role)) table.roles.push(c.role);
    const rest = [c.table, c.role, c.source];
    if (!matchesSearch([...rest, c.column, `${c.table}.${c.column}`], search)) continue;
    table.columns.push(c);
    if (!matchesSearch(rest, search)) table.byColumn = true;
  }
  return [...tables.values()].filter((table) => table.columns.length > 0);
}

/**
 * REQ-2277: the columns a detail panel lists, however many: one row per table with its number of
 * columns and what they share, opening to its columns, under a search by table, column or role that
 * opens the tables it finds a column of. It scrolls inside its own height, which a short list does
 * not fill, and draws only the rows in view.
 */
export function ColumnsByTable({
  columns,
  testId,
}: {
  columns: readonly ListedColumn[];
  testId: string;
}) {
  const { t } = useTranslation();
  const [query, setQuery] = useState("");
  const [opened, setOpened] = useState<ReadonlySet<number>>(new Set());
  // What the reader opened or closed of this search's result: the next search starts without it.
  const [inSearch, setInSearch] = useState<ReadonlyMap<number, boolean>>(new Map());
  const [top, setTop] = useState(0);
  const scroller = useRef<HTMLDivElement>(null);
  const tables = useMemo(() => tablesOf(columns, query), [columns, query]);
  const isOpen = (table: TableEntry) =>
    inSearch.get(table.id) ?? (table.byColumn || opened.has(table.id));
  const rows: Row[] = tables.flatMap((table) => [
    { table, column: null },
    ...(isOpen(table) ? table.columns.map((column) => ({ table, column })) : []),
  ]);

  const search = (q: string) => {
    setQuery(q);
    setInSearch(new Map());
    setTop(0);
    if (scroller.current) scroller.current.scrollTop = 0;
  };
  const toggle = (table: TableEntry) => {
    const open = !isOpen(table);
    if (query.trim() !== "") {
      setInSearch((held) => new Map(held).set(table.id, open));
      return;
    }
    setOpened((held) => {
      const next = new Set(held);
      if (open) next.add(table.id);
      else next.delete(table.id);
      return next;
    });
  };

  const total = rows.length * COLUMNS_ROW_HEIGHT;
  const height = Math.min(total, COLUMNS_MAX_HEIGHT);
  // Closing a table shortens the list before the browser tells of the scroll that follows.
  const from = Math.min(top, total - height);
  const first = Math.max(0, Math.floor(from / COLUMNS_ROW_HEIGHT) - OVERSCAN);
  const last = Math.ceil((from + height) / COLUMNS_ROW_HEIGHT) + OVERSCAN;
  return (
    <Stack gap={6} data-testid={testId}>
      <FilterInput
        value={query}
        onChange={search}
        placeholder={t(
          columns.some((c) => c.role !== undefined)
            ? "columnsByTable.searchWithRole"
            : "columnsByTable.search",
        )}
        testId={`${testId}-search`}
        remember={false}
      />
      {rows.length === 0 ? (
        <EmptyState
          message={t("columnsByTable.noMatch")}
          action={{ label: t("detailInList.clearSearch"), onClick: () => search("") }}
          testId={`${testId}-none`}
        />
      ) : (
        <div
          ref={scroller}
          className="columns-by-table"
          style={{ height }}
          onScroll={(e) => setTop(e.currentTarget.scrollTop)}
          data-testid={`${testId}-scroller`}
        >
          <ul style={{ height: total, paddingTop: first * COLUMNS_ROW_HEIGHT }}>
            {rows.slice(first, last).map(({ table, column }, i) => (
              <li
                key={column === null ? table.id : `${table.id}.${column.column}`}
                className={column === null ? undefined : "columns-by-table__column"}
                style={{ height: COLUMNS_ROW_HEIGHT }}
                aria-setsize={rows.length}
                aria-posinset={first + i + 1}
                data-testid={
                  column === null
                    ? `${testId}-table-${table.id}`
                    : `${testId}-column-${table.id}-${column.column}`
                }
              >
                {column === null ? (
                  <TableLine
                    table={table}
                    open={isOpen(table)}
                    onToggle={() => toggle(table)}
                    testId={testId}
                  />
                ) : (
                  <ColumnLine column={column} />
                )}
              </li>
            ))}
          </ul>
        </div>
      )}
    </Stack>
  );
}

/** One line of a row: cut where it does not fit, and then whole in its hint. */
function Line({
  text,
  className,
  children,
}: {
  text: string;
  className?: string;
  children: ReactNode;
}) {
  const { ref, cut } = useCut<HTMLSpanElement>(text);
  return (
    <Tip text={cut ? text : false}>
      <span ref={ref} className={`columns-by-table__line${className ? ` ${className}` : ""}`}>
        {children}
      </span>
    </Tip>
  );
}

function TableLine({
  table,
  open,
  onToggle,
  testId,
}: {
  table: TableEntry;
  open: boolean;
  onToggle: () => void;
  testId: string;
}) {
  const { t } = useTranslation();
  const label = t(open ? "columnsByTable.close" : "columnsByTable.open", { table: table.name });
  const Chevron = open ? ChevronDown : ChevronRight;
  return (
    <>
      <ActionIcon
        variant="subtle"
        color="gray"
        size="xs"
        aria-label={label}
        aria-expanded={open}
        onClick={onToggle}
        data-testid={`${testId}-toggle-${table.id}`}
      >
        <Chevron size={14} aria-hidden />
      </ActionIcon>
      <Line text={table.name} className="columns-by-table__name">
        <EntityLink kind="table" id={table.id}>
          {table.name}
        </EntityLink>
      </Line>
      <Text span inherit c="dimmed" className="columns-by-table__count">
        {table.columns.length === table.total
          ? t("columnsByTable.count", { count: table.total })
          : t("columnsByTable.countFound", { found: table.columns.length, count: table.total })}
      </Text>
      {table.roles.length > 0 && (
        <Line text={table.roles.join(", ")}>
          <Trans
            i18nKey="columnsByTable.restrictedTo"
            components={{
              roles: (
                <span>
                  {table.roles.map((role, i) => (
                    <span key={role}>
                      {i > 0 && ", "}
                      <EntityLink kind="role" id={role}>
                        {role}
                      </EntityLink>
                    </span>
                  ))}
                </span>
              ),
            }}
          />
        </Line>
      )}
      {table.source !== undefined && (
        <Line text={table.source}>
          <EntityLink kind="source" id={table.source}>
            {table.source}
          </EntityLink>
        </Line>
      )}
    </>
  );
}

function ColumnLine({ column: c }: { column: ListedColumn }) {
  const link = (
    <EntityLink kind="column" id={c.column} table={c.tableId}>
      {c.column}
    </EntityLink>
  );
  if (c.role === undefined) return <Line text={c.column}>{link}</Line>;
  return (
    <Line text={`${c.column}, ${c.role}`}>
      <Trans
        i18nKey="securityPage.restrictedColumn"
        values={{ column: c.column, role: c.role }}
        components={{
          column: link,
          role: (
            <EntityLink kind="role" id={c.role}>
              {c.role}
            </EntityLink>
          ),
        }}
      />
    </Line>
  );
}
