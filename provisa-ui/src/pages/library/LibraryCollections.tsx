// Copyright (c) 2026 Kenneth Stott
// Canary: 0e1d6a3b-7f42-4c58-9a21-c5d8e3b7f914
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2389: the folders and GitHub repositories the library reads, each file a document of the list
// below. Each shows its scan status; its panel shows where it reads from, what the last scan did and
// what it could not take, and the library-editing right rescans and removes it there.

import { useState } from "react";
import { useTranslation } from "react-i18next";
import { ActionIcon, Alert, Badge, Group, Stack, Table, Text } from "@mantine/core";
import { RefreshCw, TriangleAlert } from "lucide-react";
import {
  removeLibraryCollection,
  rescanLibraryCollection,
  type LibraryCollection,
} from "../../api/referenceLibrary";
import { CollapsibleItem, Collapsibles } from "../../components/collapsible/Collapsible";
import { DetailFields } from "../../components/detail/DetailFields";
import { PanelDelete } from "../../components/list/PanelDelete";
import { PanelActions } from "../../components/list/SplitPane";
import { Tip } from "../../components/Tip";
import { ReaderBadges } from "./LibraryBadges";
import { collectionSource, when } from "./libraryParts";

/** A collection's scan status. */
export function ScanBadge({ c, testId }: { c: LibraryCollection; testId?: string }) {
  const { t } = useTranslation();
  if (c.scan_status === "ready") {
    return (
      <Badge size="xs" variant="light" color="green" data-testid={testId}>
        {t("referenceLibrary.scanReady")}
      </Badge>
    );
  }
  if (c.scan_status === "failed") {
    return (
      <Tip text={c.scan_error ?? ""}>
        <Badge size="xs" variant="light" color="red" data-testid={testId}>
          {t("referenceLibrary.scanFailed")}
        </Badge>
      </Tip>
    );
  }
  const r = c.scan_report;
  return (
    <Badge size="xs" variant="light" color="blue" data-testid={testId}>
      {r && r.to_read > 0
        ? t("referenceLibrary.scanProgress", { done: r.read, total: r.to_read })
        : t("referenceLibrary.scanScanning")}
    </Badge>
  );
}

export function LibraryCollectionList({
  collections,
  selected,
  onSelect,
}: {
  collections: LibraryCollection[];
  selected: number | null;
  onSelect: (id: number) => void;
}) {
  const { t, i18n } = useTranslation();
  if (collections.length === 0) return null;
  return (
    <Collapsibles id="library.collections" testId="reflib-collections">
      <CollapsibleItem value="collections" defaultOpen title={t("referenceLibrary.collections")}>
        <Table highlightOnHover data-testid="reflib-collections-table">
          <Table.Thead>
            <Table.Tr>
              <Table.Th>{t("referenceLibrary.colTitle")}</Table.Th>
              <Table.Th>{t("referenceLibrary.colSource")}</Table.Th>
              <Table.Th>{t("referenceLibrary.colScan")}</Table.Th>
              <Table.Th>{t("referenceLibrary.colDocuments")}</Table.Th>
              <Table.Th>{t("referenceLibrary.colReaders")}</Table.Th>
              <Table.Th>{t("referenceLibrary.fieldScanned")}</Table.Th>
            </Table.Tr>
          </Table.Thead>
          <Table.Tbody>
            {collections.map((c) => (
              <Table.Tr
                key={c.id}
                data-testid={`reflib-collection-${c.id}`}
                aria-selected={selected === c.id}
                bg={selected === c.id ? "var(--mantine-primary-color-light)" : undefined}
                style={{ cursor: "pointer" }}
                onClick={() => onSelect(c.id)}
              >
                <Table.Td>
                  <Text size="sm" fw={600}>
                    {c.title}
                  </Text>
                </Table.Td>
                <Table.Td>
                  <Text size="xs" ff="monospace" style={{ wordBreak: "break-all" }}>
                    {collectionSource(c)}
                  </Text>
                </Table.Td>
                <Table.Td>
                  <ScanBadge c={c} testId={`reflib-scan-${c.id}`} />
                </Table.Td>
                <Table.Td>
                  <Text size="xs">{c.documents}</Text>
                </Table.Td>
                <Table.Td>
                  <ReaderBadges domains={c.domains} />
                </Table.Td>
                <Table.Td>
                  <Text size="xs">{when(c.scanned_at ?? c.added_at, i18n.language)}</Text>
                </Table.Td>
              </Table.Tr>
            ))}
          </Table.Tbody>
        </Table>
      </CollapsibleItem>
    </Collapsibles>
  );
}

export function LibraryCollectionPanel({
  c,
  canEdit,
  onChanged,
  onRemoved,
}: {
  c: LibraryCollection;
  canEdit: boolean;
  onChanged: (c: LibraryCollection) => void;
  onRemoved: (id: number) => void;
}) {
  const { t, i18n } = useTranslation();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const report = c.scan_report;

  const rescan = async () => {
    setError("");
    setBusy(true);
    try {
      onChanged(await rescanLibraryCollection(c.id));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Stack gap="sm" data-testid={`reflib-collection-detail-${c.id}`}>
      {canEdit && (
        <PanelActions>
          <fieldset className="panel-action-set">
            <Group gap="xs">
              <Tip text={t("referenceLibrary.rescan")} named>
                <ActionIcon
                  aria-label={t("referenceLibrary.rescan")}
                  data-testid="reflib-rescan"
                  loading={busy}
                  disabled={c.scan_status === "scanning"}
                  onClick={rescan}
                >
                  <RefreshCw size={14} />
                </ActionIcon>
              </Tip>
              <PanelDelete
                itemKey={`collection-${c.id}`}
                title={t("referenceLibrary.removeCollectionTitle")}
                consequence={t("referenceLibrary.removeCollectionConsequence", {
                  title: c.title,
                  n: c.documents,
                })}
                confirmLabel={t("referenceLibrary.remove")}
                ariaLabel={t("referenceLibrary.remove")}
                testId="reflib-collection-remove"
                confirmTestId="reflib-collection-confirm"
                onDelete={async () => {
                  await removeLibraryCollection(c.id);
                  onRemoved(c.id);
                }}
              />
            </Group>
          </fieldset>
        </PanelActions>
      )}
      {error && (
        <Alert color="red" icon={<TriangleAlert size={16} />} data-testid="reflib-collection-error">
          {error}
        </Alert>
      )}
      <DetailFields
        testId={`reflib-collection-read-${c.id}`}
        fields={[
          { label: t("referenceLibrary.fieldTitle"), value: c.title },
          {
            label: t("referenceLibrary.fieldSource"),
            value: (
              <Text size="sm" ff="monospace" style={{ wordBreak: "break-all" }}>
                {collectionSource(c)}
              </Text>
            ),
          },
          { label: t("referenceLibrary.fieldGlob"), value: c.glob },
          { label: t("referenceLibrary.fieldExcludeDirs"), value: c.exclude_dirs.join(", ") },
          {
            label: t("referenceLibrary.fieldReaders"),
            value: <ReaderBadges domains={c.domains} />,
          },
          {
            label: t("referenceLibrary.colScan"),
            value: <ScanBadge c={c} testId="reflib-collection-scan" />,
          },
          ...(c.scan_error
            ? [{ label: t("referenceLibrary.fieldIndexError"), value: c.scan_error }]
            : []),
          {
            label: t("referenceLibrary.fieldScanned"),
            value: c.scanned_at ? when(c.scanned_at, i18n.language) : "",
          },
          ...(c.last_commit
            ? [{ label: t("referenceLibrary.fieldCommit"), value: c.last_commit.slice(0, 12) }]
            : []),
          {
            label: t("referenceLibrary.fieldLastScan"),
            value: report
              ? t("referenceLibrary.scanReport", {
                  added: report.added,
                  changed: report.changed,
                  unchanged: report.unchanged,
                  retired: report.retired,
                })
              : "",
            testId: "reflib-collection-report",
          },
        ]}
      />
      {report && report.skipped.length > 0 && (
        <Stack gap={4} data-testid="reflib-collection-skipped">
          <Text size="sm" fw={600}>
            {t("referenceLibrary.skippedHeading")}
          </Text>
          {report.skipped.map((s) => (
            <Text key={s.path} size="xs">
              <Text span ff="monospace" size="xs">
                {s.path}
              </Text>
              {": "}
              {s.reason}
            </Text>
          ))}
        </Stack>
      )}
    </Stack>
  );
}
