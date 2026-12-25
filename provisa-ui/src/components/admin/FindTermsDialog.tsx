// Copyright (c) 2026 Kenneth Stott
// Canary: 2f7a9c40-b18e-4d63-95c2-6e0d8b3a1f57
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2179: the glossary's Find terms. The steward picks a reference library
// document they may read, or gives a new one as a file or URL (it joins the library as proposed,
// in the domains they are working in), and starts a scan. The scans made so far are listed below,
// each opening its review queue, and any can be scanned again on demand (REQ-2185): nothing is
// re-reviewed automatically. REQ-2202: or the steward picks a registered table -- its domain, the
// table, its id column and its text column -- and each row is scanned as one passage; a table scan
// adds nothing to the library.

import { useCallback, useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  type ComboboxData,
  Alert,
  Badge,
  Button,
  FileInput,
  Group,
  SegmentedControl,
  Stack,
  Table,
  Text,
  TextInput,
  Title,
} from "@mantine/core";
import { DataMultiSelect as MultiSelect, Select } from "../Select";
import { ModalLayout } from "../modal/ModalLayout";
import { RotateCw, ScanSearch } from "lucide-react";
import {
  fetchScannableDocuments,
  fetchScans,
  startScan,
  type Scan,
  type ScannableDocument,
  type ScanSource,
  type TableScanSource,
} from "../../api/termFinding";
import type { GlossaryTermSummary } from "../../api/glossary";
import { useTables } from "../../hooks/useAdminQueries";
import { isUserTable } from "../../pages/tables/modeling/columns";
import { ChoiceField } from "../../pages/tables/modeling/pickers";
import { useColumnOptions } from "../../pages/tables/modeling/useModelTables";
import { ListPager } from "../list/ListTable";
import { useListPage } from "../list/useListSortGroup";
import { FormField, FormFooter, FormLayout } from "../form/FormLayout";
import { Tip } from "../Tip";
import { ScanStatusBadge, TermReviewQueue } from "./TermReviewQueue";
import { useScanProgress } from "./useScanProgress";
import { documentMark } from "../../lib/documentMark";
import { useViewDomains } from "../../lib/viewDomains";
import { ACCEPT } from "../../pages/library/libraryParts";

/** How often the list is read again while a scan in it is running, in milliseconds. */
const POLL_MS = 2000;

type Origin = "document" | "table";
type Mode = "library" | "file" | "url";

/** How a table is read: each row a term with its definition (no model), or text the model reads
 * for the terms it defines. */
type Reads = "terms" | "text";

interface TablePick {
  reads: Reads;
  domain: string | null;
  table: string | null;
  /** The term column, or the id column. */
  keyColumn: string | null;
  /** The definition column, or the text column. */
  textColumn: string | null;
}

const NO_TABLE: TablePick = {
  reads: "terms",
  domain: null,
  table: null,
  keyColumn: null,
  textColumn: null,
};

/** The table a scan reads, for a source that holds definitions or documentation: how it is read,
 * a domain, a registered table in it and its two columns, picked with the pickers the modeling
 * forms use. Drafts are in no role's schema, so none is offered. */
function TableFields({ value, onChange }: { value: TablePick; onChange: (v: TablePick) => void }) {
  const { t } = useTranslation();
  const { tables } = useTables();
  const scannable = useMemo(
    () => tables.filter((tbl) => isUserTable(tbl) && !tbl.withdrawn),
    [tables],
  );
  const domains = useMemo(
    () =>
      [...new Set(scannable.map((tbl) => tbl.domainId))]
        .sort()
        .map((id) => ({ value: id, label: id })),
    [scannable],
  );
  const inDomain = scannable.filter((tbl) => tbl.domainId === value.domain);
  const picked = inDomain.find((tbl) => tbl.tableName === value.table);
  const columns = useColumnOptions(picked?.columns ?? []);
  const terms = value.reads === "terms";
  return (
    <>
      <FormField size="full">
        <SegmentedControl
          data-testid="find-terms-table-reads"
          value={value.reads}
          onChange={(v) =>
            onChange({ ...value, reads: v as Reads, keyColumn: null, textColumn: null })
          }
          data={[
            { value: "terms", label: t("findTerms.tableTerms") },
            { value: "text", label: t("findTerms.tableText") },
          ]}
        />
      </FormField>
      <ChoiceField
        label={t("findTerms.tableDomain")}
        docs="ontology/#finding-terms-in-documents-and-tables"
        help={t("findTerms.tableDomainHelp")}
        required
        testId="find-terms-table-domain"
        data={domains}
        value={value.domain}
        onChange={(domain) => onChange({ ...NO_TABLE, reads: value.reads, domain })}
      />
      <ChoiceField
        label={t("findTerms.table")}
        docs="ontology/#finding-terms-in-documents-and-tables"
        help={t("findTerms.tableHelp")}
        required
        testId="find-terms-table"
        data={inDomain.map((tbl) => ({ value: tbl.tableName, label: tbl.alias || tbl.tableName }))}
        value={value.table}
        onChange={(table) =>
          onChange({ ...NO_TABLE, reads: value.reads, domain: value.domain, table })
        }
        placeholder={t("findTerms.tablePlaceholder")}
        disabled={!value.domain}
      />
      <ChoiceField
        label={t(terms ? "findTerms.termColumn" : "findTerms.idColumn")}
        docs="ontology/#finding-terms-in-documents-and-tables"
        help={t(terms ? "findTerms.termColumnHelp" : "findTerms.idColumnHelp")}
        required
        testId={terms ? "find-terms-term-column" : "find-terms-id-column"}
        data={terms ? columns.all : columns.keys}
        value={value.keyColumn}
        onChange={(keyColumn) => onChange({ ...value, keyColumn })}
        disabled={!picked}
      />
      <ChoiceField
        label={t(terms ? "findTerms.definitionColumn" : "findTerms.textColumn")}
        docs="ontology/#finding-terms-in-documents-and-tables"
        help={t(terms ? "findTerms.definitionColumnHelp" : "findTerms.textColumnHelp")}
        required
        testId={terms ? "find-terms-definition-column" : "find-terms-text-column"}
        data={columns.all}
        value={value.textColumn}
        onChange={(textColumn) => onChange({ ...value, textColumn })}
        disabled={!picked}
      />
    </>
  );
}

function tableSource(pick: TablePick): TableScanSource | null {
  const { reads, domain, table, keyColumn, textColumn } = pick;
  if (!domain || !table || !keyColumn || !textColumn) return null;
  return reads === "terms"
    ? { domain, table, term_column: keyColumn, definition_column: textColumn }
    : { domain, table, id_column: keyColumn, text_column: textColumn };
}

/** The chooser: a library document, or a new file or URL, and the steward's domains. */
function ScanForm({
  documents,
  domainOptions,
  domainsEnabled,
  defaultDomains,
  onStarted,
}: {
  documents: ScannableDocument[];
  domainOptions: ComboboxData;
  domainsEnabled: boolean;
  defaultDomains: string[];
  onStarted: (scan: Scan) => void;
}) {
  const { t } = useTranslation();
  const [origin, setOrigin] = useState<Origin>("document");
  const [table, setTable] = useState<TablePick>(NO_TABLE);
  const [mode, setMode] = useState<Mode>(documents.length ? "library" : "file");
  const [documentId, setDocumentId] = useState<string | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [url, setUrl] = useState("");
  const [domains, setDomains] = useState<string[]>(defaultDomains);
  const [problem, setProblem] = useState("");
  const [starting, setStarting] = useState(false);
  // REQ-2253: the scan works only within the navbar filter's selection.
  const viewDomains = useViewDomains();

  const source = (): ScanSource | null => {
    if (origin === "table") {
      const picked = tableSource(table);
      return picked ? { table: picked } : null;
    }
    if (mode === "library") return documentId ? { document_id: Number(documentId) } : null;
    if (mode === "file") return file ? { file } : null;
    return url.trim() ? { url: url.trim() } : null;
  };

  const start = async () => {
    setProblem("");
    const chosen = source();
    if (chosen === null) {
      setProblem(
        t(
          origin === "document"
            ? "findTerms.chooseDocument"
            : table.reads === "terms"
              ? "findTerms.chooseTerms"
              : "findTerms.chooseTable",
        ),
      );
      return;
    }
    if (domainsEnabled && domains.length === 0) {
      setProblem(t("findTerms.chooseDomains"));
      return;
    }
    setStarting(true);
    try {
      const { scan } = await startScan(chosen, domainsEnabled ? domains : [], viewDomains);
      onStarted(scan);
    } catch (e) {
      setProblem(e instanceof Error ? e.message : String(e));
    } finally {
      setStarting(false);
    }
  };

  return (
    <FormLayout>
      <FormField size="full">
        <Text size="sm" c="dimmed" data-testid="find-terms-intro">
          {t("findTerms.intro")}
        </Text>
      </FormField>
      <FormField size="full">
        <SegmentedControl
          data-testid="find-terms-origin"
          value={origin}
          onChange={(v) => {
            setOrigin(v as Origin);
            setProblem("");
          }}
          data={[
            { value: "document", label: t("findTerms.fromDocument") },
            { value: "table", label: t("findTerms.fromTable") },
          ]}
        />
      </FormField>
      {origin === "table" && (
        <>
          <TableFields value={table} onChange={setTable} />
          <FormField size="full">
            <Text size="xs" c="dimmed" data-testid="find-terms-table-note">
              {t("findTerms.tableNote")}
            </Text>
          </FormField>
        </>
      )}
      {origin === "document" && (
        <FormField size="full">
          <SegmentedControl
            data-testid="find-terms-mode"
            value={mode}
            onChange={(v) => setMode(v as Mode)}
            data={[
              { value: "library", label: t("findTerms.fromLibrary") },
              { value: "file", label: t("findTerms.newFile") },
              {
                value: "url",
                // REQ-2201: what a demo's tour presses to give the document by its address.
                label: <span data-testid="find-terms-mode-url">{t("findTerms.newUrl")}</span>,
              },
            ]}
          />
        </FormField>
      )}
      {origin === "document" && mode === "library" && (
        <FormField
          size="long"
          docs="ontology/#finding-terms-in-documents-and-tables"
          help={t("findTerms.documentHelp")}
        >
          {documents.length ? (
            <Select
              label={t("findTerms.document")}
              placeholder={t("findTerms.documentPlaceholder")}
              data-testid="find-terms-document"
              searchable
              value={documentId}
              onChange={setDocumentId}
              data={documents.map((d) => ({ value: String(d.id), label: d.title }))}
            />
          ) : (
            <Text size="sm" c="dimmed" data-testid="find-terms-no-documents">
              {t("findTerms.noDocuments")}
            </Text>
          )}
        </FormField>
      )}
      {origin === "document" && mode === "file" && (
        <FormField
          size="long"
          docs="ontology/#finding-terms-in-documents-and-tables"
          help={t("findTerms.fileHelp")}
        >
          <FileInput
            label={t("findTerms.file")}
            data-testid="find-terms-file"
            accept={ACCEPT}
            value={file}
            onChange={setFile}
            clearable
          />
        </FormField>
      )}
      {origin === "document" && mode === "url" && (
        <FormField
          size="long"
          docs="ontology/#finding-terms-in-documents-and-tables"
          help={t("findTerms.urlHelp")}
        >
          <TextInput
            label={t("findTerms.url")}
            data-testid="find-terms-url"
            placeholder="https://"
            value={url}
            onChange={(e) => setUrl(e.currentTarget.value)}
          />
        </FormField>
      )}
      {origin === "document" && mode !== "library" && (
        <FormField size="full">
          <Text size="xs" c="dimmed" data-testid="find-terms-new-note">
            {t("findTerms.newDocumentNote")}
          </Text>
        </FormField>
      )}
      {domainsEnabled && (
        <FormField
          size="long"
          docs="ontology/#finding-terms-in-documents-and-tables"
          help={t("findTerms.domainsHelp")}
        >
          <MultiSelect
            label={t("findTerms.domains")}
            data-testid="find-terms-domains"
            data={domainOptions}
            value={domains}
            onChange={setDomains}
            required
          />
        </FormField>
      )}
      {problem && (
        <FormField size="full">
          <Alert color="red" data-testid="find-terms-problem">
            {problem}
          </Alert>
        </FormField>
      )}
      <FormField size="full">
        <Text size="xs" c="dimmed">
          {origin === "table" && table.reads === "terms"
            ? t("findTerms.termsNote")
            : t("findTerms.budgetNote")}
        </Text>
      </FormField>
      {/* REQ-2277 rule 10: the scan's Start is the dialog's action, in its button bar. */}
      <FormFooter
        action={
          <Button
            leftSection={<ScanSearch size={14} />}
            onClick={() => void start()}
            loading={starting}
            // REQ-2115: a scan runs and spends the model's budget; Polly asks the user first.
            data-changes="true"
            data-testid="find-terms-start"
          >
            {t("findTerms.start")}
          </Button>
        }
      />
    </FormLayout>
  );
}

function ScanList({
  scans,
  onOpen,
  onRescan,
}: {
  scans: Scan[];
  onOpen: (id: number) => void;
  onRescan: (scan: Scan) => void;
}) {
  const { t, i18n } = useTranslation();
  const progress = useScanProgress();
  // REQ-2367: every scan made is kept, so the list draws one page of them.
  const page = useListPage(scans, "find-terms-scans");
  if (!scans.length) {
    return (
      <Text size="sm" c="dimmed" data-testid="find-terms-no-scans">
        {t("findTerms.scansEmpty")}
      </Text>
    );
  }
  return (
    <>
      <Table striped highlightOnHover data-testid="find-terms-scans">
        <Table.Thead>
          <Table.Tr>
            <Table.Th>{t("findTerms.colDocument")}</Table.Th>
            <Table.Th>{t("findTerms.colStarted")}</Table.Th>
            <Table.Th>{t("findTerms.colStatus")}</Table.Th>
            <Table.Th>{t("findTerms.colQueue")}</Table.Th>
            <Table.Th />
          </Table.Tr>
        </Table.Thead>
        <Table.Tbody>
          {page.rows.map((s) => {
            const draft = s.counts.draft ?? 0;
            const decided =
              (s.counts.accepted ?? 0) + (s.counts.merged ?? 0) + (s.counts.rejected ?? 0);
            return (
              <Table.Tr
                key={s.id}
                data-testid={`find-terms-scan-${s.id}`}
                // REQ-2201: a demo's tour opens the scan of a document done ahead, by its address.
                data-scan-source={documentMark(s.document_source)}
                data-scan-status={s.status}
              >
                <Table.Td>
                  <Group gap={6} wrap="nowrap">
                    <Text size="sm">{s.document_title}</Text>
                    {s.source_table && (
                      <Tip
                        text={t(
                          "term_column" in s.source_table
                            ? "findTerms.tableTermsHint"
                            : "findTerms.tableScanHint",
                          { ...s.source_table },
                        )}
                      >
                        <Badge
                          size="xs"
                          variant="light"
                          color="blue"
                          data-testid={`find-terms-table-scan-${s.id}`}
                        >
                          {t("findTerms.tableScan")}
                        </Badge>
                      </Tip>
                    )}
                    {s.document_removed && (
                      <Tip text={t("findTerms.removedDocumentHint")}>
                        <Badge size="xs" variant="light" color="gray">
                          {t("findTerms.removedDocument")}
                        </Badge>
                      </Tip>
                    )}
                  </Group>
                </Table.Td>
                <Table.Td>
                  <Text size="sm">{new Date(s.started_at).toLocaleString(i18n.language)}</Text>
                </Table.Td>
                <Table.Td>
                  <Stack gap={2} align="flex-start">
                    <ScanStatusBadge status={s.status} />
                    {s.status === "running" && (
                      <Text size="xs" c="dimmed" data-testid={`find-terms-progress-${s.id}`}>
                        {progress(s)}
                      </Text>
                    )}
                    {s.status === "failed" && (
                      <Text size="xs" c="red" data-testid={`find-terms-stopped-${s.id}`}>
                        {s.error}
                      </Text>
                    )}
                  </Stack>
                </Table.Td>
                <Table.Td>
                  <Text size="sm">{t("findTerms.queueCounts", { draft, decided })}</Text>
                </Table.Td>
                <Table.Td>
                  <Group gap="xs" justify="flex-end" wrap="nowrap">
                    {(s.document_id !== null || s.source_table) && (
                      <Tip
                        text={t(
                          s.source_table ? "findTerms.rescanTableHint" : "findTerms.rescanHint",
                        )}
                      >
                        <Button
                          size="xs"
                          variant="subtle"
                          leftSection={<RotateCw size={12} />}
                          onClick={() => onRescan(s)}
                          data-changes="true"
                          data-testid={`find-terms-rescan-${s.id}`}
                        >
                          {t("findTerms.rescan")}
                        </Button>
                      </Tip>
                    )}
                    <Button
                      size="xs"
                      variant="light"
                      onClick={() => onOpen(s.id)}
                      data-testid={`find-terms-open-${s.id}`}
                      data-find-terms-open
                    >
                      {t("findTerms.open")}
                    </Button>
                  </Group>
                </Table.Td>
              </Table.Tr>
            );
          })}
        </Table.Tbody>
      </Table>
      <ListPager state={page.state} />
    </>
  );
}

export function FindTermsDialog({
  terms,
  domainOptions,
  domainsEnabled,
  defaultDomains,
  openScan,
  openDraft = null,
  onOpenScan,
  onClose,
  onGlossaryChanged,
}: {
  terms: GlossaryTermSummary[];
  domainOptions: ComboboxData;
  domainsEnabled: boolean;
  defaultDomains: string[];
  /** REQ-2277 rule 4: the scan whose review is shown, as the dialog's deep link names it; null
   *  while the dialog shows the scan form and the scans made so far. */
  openScan: number | null;
  /** The draft the review opens at, when its link names one. */
  openDraft?: number | null;
  /** Shows a scan's review, or the list again (null). */
  onOpenScan: (scanId: number | null) => void;
  onClose: () => void;
  onGlossaryChanged: () => void;
}) {
  const { t } = useTranslation();
  const [documents, setDocuments] = useState<ScannableDocument[] | null>(null);
  // Null until the first read returns, so the list never claims "nothing scanned" before it knows.
  const [scans, setScans] = useState<Scan[] | null>(null);
  const [problem, setProblem] = useState("");
  // REQ-2253: only the documents and scans of the navbar filter's selection are offered.
  const viewDomains = useViewDomains();

  const load = useCallback(async () => {
    try {
      const [docs, found] = await Promise.all([
        fetchScannableDocuments(viewDomains),
        fetchScans(viewDomains),
      ]);
      setDocuments(docs);
      setScans(found);
    } catch (e) {
      setProblem(e instanceof Error ? e.message : String(e));
      setDocuments([]);
    }
  }, [viewDomains]);

  useEffect(() => {
    const timer = window.setTimeout(() => void load(), 0);
    return () => window.clearTimeout(timer);
  }, [load]);

  // While the list shows a running scan it is read again, until each has ended.
  const running = openScan === null && !!scans?.some((s) => s.status === "running");
  useEffect(() => {
    if (!running) return;
    const timer = window.setTimeout(() => {
      fetchScans(viewDomains).then(setScans, (e: unknown) =>
        setProblem(e instanceof Error ? e.message : String(e)),
      );
    }, POLL_MS);
    return () => window.clearTimeout(timer);
  }, [running, scans, viewDomains]);

  const rescan = async (s: Scan) => {
    setProblem("");
    try {
      const again: ScanSource = s.source_table
        ? { table: s.source_table }
        : { document_id: s.document_id! };
      const { scan } = await startScan(again, s.domains, viewDomains);
      onOpenScan(scan.id);
    } catch (e) {
      setProblem(e instanceof Error ? e.message : String(e));
    }
  };

  return (
    <ModalLayout
      opened
      onClose={onClose}
      title={t("findTerms.title")}
      size="min(1400px, 94vw)"
      data-testid="find-terms-dialog"
    >
      {openScan !== null ? (
        <TermReviewQueue
          scanId={openScan}
          atDraft={openDraft}
          terms={terms}
          onBack={() => {
            onOpenScan(null);
            void load();
          }}
          onGlossaryChanged={onGlossaryChanged}
        />
      ) : (
        <Stack gap="lg">
          {documents !== null && (
            <ScanForm
              documents={documents}
              domainOptions={domainOptions}
              domainsEnabled={domainsEnabled}
              defaultDomains={defaultDomains}
              onStarted={(scan) => onOpenScan(scan.id)}
            />
          )}
          {problem && (
            <Alert color="red" data-testid="find-terms-load-problem">
              {problem}
            </Alert>
          )}
          <Stack gap="xs">
            <Title order={5}>{t("findTerms.scansTitle")}</Title>
            {scans !== null && (
              <ScanList scans={scans} onOpen={onOpenScan} onRescan={(s) => void rescan(s)} />
            )}
          </Stack>
        </Stack>
      )}
    </ModalLayout>
  );
}
