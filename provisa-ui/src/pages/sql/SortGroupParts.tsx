// Copyright (c) 2026 Kenneth Stott
// Canary: 401f7352-ae2c-408b-bc87-a6a9b630c95b
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The sort and group controls of a result's column header, and a group's header row: the SQL results
// grid's and an answer's table's (REQ-2427). What they order is sortGroup.ts.

import { ActionIcon, Text } from "@mantine/core";
import { ChevronDown, ChevronRight, Layers } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Tip } from "../../components/Tip";
import { columnLabel } from "../../lib/columnKeys";
import type { GridItem, GridSort } from "./sortGroup";

/** The `aria-sort` of a column's header. */
// eslint-disable-next-line react-refresh/only-export-components -- beside the header it is of
export function ariaSort(sorts: readonly GridSort[], col: string) {
  const dir = sorts.find((s) => s.col === col)?.dir;
  return dir === undefined ? undefined : dir === "asc" ? "ascending" : "descending";
}

export function SortGroupLabel({
  col,
  sorts,
  onSort,
  groupBy,
  onGroup,
}: {
  col: string;
  sorts: GridSort[];
  onSort: (col: string) => void;
  groupBy: string[];
  /** Absent where the rows are not grouped by this column. */
  onGroup?: (col: string) => void;
}) {
  const { t } = useTranslation();
  const label = columnLabel(col);
  const sortIdx = sorts.findIndex((s) => s.col === col);
  const sortEntry = sortIdx !== -1 ? sorts[sortIdx] : null;
  const groupLevel = groupBy.indexOf(col);
  const isGrouped = groupLevel !== -1;
  return (
    <div className="th-label" onClick={() => onSort(col)}>
      {/* REQ-2430: the column's name is the sort control a reader and Polly
                              reach by name and test id; its click sorts through the row's own, and
                              Enter and Space sort as a click does. */}
      <span
        role="button"
        tabIndex={0}
        aria-label={t("sqlResultsPanel.sortByCol", { label })}
        data-testid={`results-sort-${col}`}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            onSort(col);
          }
        }}
        style={{
          overflow: "hidden",
          textOverflow: "ellipsis",
          flex: 1,
        }}
      >
        {label}
      </span>
      {onGroup !== undefined && (
        <Tip
          text={
            isGrouped
              ? t("sqlResultsPanel.ungroupLevel", { level: groupLevel + 1 })
              : t("sqlResultsPanel.groupByCol", { label })
          }
          named
        >
          <ActionIcon
            component="span"
            variant="transparent"
            size="xs"
            data-testid={`results-group-${col}`}
            aria-label={
              isGrouped
                ? t("sqlResultsPanel.ungroupLevel", { level: groupLevel + 1 })
                : t("sqlResultsPanel.groupByCol", { label })
            }
            onClick={(e) => {
              e.stopPropagation();
              onGroup(col);
            }}
            style={{ opacity: isGrouped ? 1 : 0.35, flexShrink: 0 }}
          >
            <Layers
              size={11}
              color={isGrouped ? "var(--primary, #6366f1)" : undefined}
              aria-hidden="true"
            />
          </ActionIcon>
        </Tip>
      )}
      {onGroup !== undefined && isGrouped && (
        <Text span fz="0.65rem" c="var(--primary, #6366f1)">
          {groupLevel + 1}
        </Text>
      )}
      {sortEntry ? (
        <span
          style={{
            display: "flex",
            alignItems: "center",
            gap: "0.1rem",
            flexShrink: 0,
            fontSize: "0.62rem",
            color: "var(--primary)",
          }}
        >
          {sorts.length > 1 && <span style={{ opacity: 0.7 }}>{sortIdx + 1}</span>}
          <span>{sortEntry.dir === "asc" ? "▲" : "▼"}</span>
        </span>
      ) : (
        <span
          style={{
            fontSize: "0.6rem",
            color: "var(--text-muted)",
            opacity: 0.3,
          }}
        >
          ⇅
        </span>
      )}
    </div>
  );
}

export function GroupRow({
  group,
  span,
  collapsed,
  onToggle,
}: {
  group: Extract<GridItem, { type: "group" }>;
  span: number;
  collapsed: boolean;
  onToggle: (key: string) => void;
}) {
  return (
    <tr
      className="clickable"
      data-testid={`group-row-${group.col}-${group.value}`}
      onClick={() => onToggle(group.key)}
      style={{ background: "var(--surface)", cursor: "pointer" }}
    >
      <td colSpan={span} style={{ fontWeight: 600 }}>
        <span
          style={{
            display: "inline-flex",
            alignItems: "center",
            gap: "0.3rem",
            paddingInlineStart: `${group.level * 16}px`,
            // Stays in view while a table wider than its room scrolls sideways.
            position: "sticky",
            insetInlineStart: "0.5rem",
          }}
        >
          {collapsed ? (
            <ChevronRight size={12} aria-hidden="true" />
          ) : (
            <ChevronDown size={12} aria-hidden="true" />
          )}
          <span style={{ color: "var(--text-muted)", fontWeight: 400 }}>
            {columnLabel(group.col)}:
          </span>
          {group.value}
          <span style={{ color: "var(--text-muted)", fontWeight: 400 }}>({group.count})</span>
        </span>
      </td>
    </tr>
  );
}
