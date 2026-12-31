// Copyright (c) 2026 Kenneth Stott
// Canary: ae8f4c58-11fa-43b4-aad3-4cb1549e7c29
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2431: a result's commands, copy and the two downloads, in the one HoverBar over its top-right
// corner: the SQL results grid's and an answer's table's (REQ-2427). Its host is `HOVER_BAR_HOST
// results-grid-host`, which keeps the last column's title clear of them (App.css).

import { useState } from "react";
import { notifications } from "@mantine/notifications";
import { Check, Copy, FileSpreadsheet, FileText } from "lucide-react";
import { useTranslation } from "react-i18next";
import { HOVER_BAR_ICON, HoverBar, HoverBarButton } from "../../components/HoverBar";
import { columnLabel } from "../../lib/columnKeys";
import { csvText } from "./csvText";
import { downloadXlsx, type ProvenanceEntry, type XlsxLabels } from "./exportXlsx";
import { written, type GridRow, type GridSort } from "./sortGroup";

const cell = (v: unknown) => (v == null ? "" : written(v));

export function GridCommands({
  columns,
  rows,
  readAll,
  flat,
  exportName,
  provenance,
  scope,
  filters = "",
  sorts,
  groupBy,
}: {
  columns: string[];
  /** The rows held, in the reader's order. */
  rows: GridRow[];
  /** REQ-1444: reads the whole relation under the reader's choices, where `rows` is one page. */
  readAll?: () => Promise<GridRow[]>;
  /** REQ-2427: the rows held as copied and written, where a list in them is a row per item. Made
   *  when asked for: the lists of a row multiply. */
  flat?: () => { columns: string[]; rows: GridRow[] };
  /** The downloaded file's name, without extension. */
  exportName: string;
  /** REQ-1441: what produced the rows, recorded in the workbook beside the reader's choices. */
  provenance: ProvenanceEntry[];
  /** Which rows of the result the file holds. */
  scope: string;
  /** The filters in force, in words; empty without any. */
  filters?: string;
  sorts: GridSort[];
  groupBy: string[];
}) {
  const { t } = useTranslation();
  const [copied, setCopied] = useState(false);
  const [exporting, setExporting] = useState(false);

  const copy = () => {
    const held = flat ? flat() : { columns, rows };
    const lines = [
      held.columns.map(columnLabel),
      ...held.rows.map((r) => held.columns.map((c) => cell(r[c]))),
    ];
    void navigator.clipboard.writeText(lines.map((l) => l.join("\t")).join("\n")).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    });
  };

  // REQ-1444: both exports take the same rows: every one when the caller can read past its page,
  // the rows held when they are all of them.
  const runExport = async (write: (columns: string[], rows: GridRow[]) => void | Promise<void>) => {
    setExporting(true);
    try {
      if (flat) {
        const held = flat();
        await write(held.columns, held.rows);
      } else await write(columns, readAll ? await readAll() : rows);
    } catch (e) {
      notifications.show({ color: "red", message: e instanceof Error ? e.message : String(e) });
    } finally {
      setExporting(false);
    }
  };

  const writeCsv = (cols: string[], all: GridRow[]) => {
    const url = URL.createObjectURL(new Blob([csvText(cols, all)], { type: "text/csv" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = `${exportName}.csv`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const writeXlsx = async (cols: string[], all: GridRow[]) => {
    const none = t("sqlResultsPanel.provNone");
    const entries: ProvenanceEntry[] = [
      ...provenance,
      { label: t("sqlResultsPanel.provExportedAt"), value: new Date().toISOString() },
      { label: t("sqlResultsPanel.provScope"), value: scope },
      { label: t("sqlResultsPanel.provRowsExported"), value: String(all.length) },
      { label: t("sqlResultsPanel.provFilters"), value: filters || none },
      {
        label: t("sqlResultsPanel.provSort"),
        value: sorts.map((s) => `${columnLabel(s.col)} ${s.dir}`).join(", ") || none,
      },
      {
        label: t("sqlResultsPanel.provGroupBy"),
        value: groupBy.map(columnLabel).join(", ") || none,
      },
    ];
    const labels: XlsxLabels = {
      dataSheet: t("sqlResultsPanel.sheetData"),
      provenanceSheet: t("sqlResultsPanel.sheetProvenance"),
      fact: t("sqlResultsPanel.provFact"),
      detail: t("sqlResultsPanel.provDetail"),
      column: t("sqlResultsPanel.colColumn"),
      writtenAs: t("sqlResultsPanel.provWrittenAs"),
      columnsHeading: t("sqlResultsPanel.provColumnsHeading"),
      typeNumber: t("sqlResultsPanel.provTypeNumber"),
      typeDate: t("sqlResultsPanel.provTypeDate"),
      typeText: t("sqlResultsPanel.provTypeText"),
    };
    await downloadXlsx(`${exportName}.xlsx`, cols, all, entries, labels);
  };

  return (
    <HoverBar testId="results-grid-commands" label={t("sqlResultsPanel.commands")}>
      <HoverBarButton
        label={copied ? t("sqlResultsPanel.copied") : t("sqlResultsPanel.copy")}
        icon={
          copied ? (
            <Check size={HOVER_BAR_ICON} style={{ color: "var(--approve)" }} />
          ) : (
            <Copy size={HOVER_BAR_ICON} />
          )
        }
        onClick={copy}
        testId="copy-results-btn"
        changes={false}
      />
      <HoverBarButton
        label={t("sqlResultsPanel.downloadCsv")}
        icon={<FileText size={HOVER_BAR_ICON} />}
        onClick={() => void runExport(writeCsv)}
        disabled={exporting}
        testId="download-csv-btn"
        changes={false}
      />
      <HoverBarButton
        label={t("sqlResultsPanel.downloadXlsx")}
        icon={<FileSpreadsheet size={HOVER_BAR_ICON} />}
        onClick={() => void runExport(writeXlsx)}
        disabled={exporting}
        testId="download-xlsx-btn"
        changes={false}
      />
    </HoverBar>
  );
}
