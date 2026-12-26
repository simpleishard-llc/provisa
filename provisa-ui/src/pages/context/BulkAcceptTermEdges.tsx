// Copyright (c) 2026 Kenneth Stott
// Canary: 299c240d-0ab5-4bb5-9e3b-4bb2628a5b1e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-03, BULK ACCEPT and BULK ACCEPT UNDOES AS ONE): on Context Health, a
// steward accepts the suggested term edges of the uncovered table relationships together. The
// dialog previews every mapping before any is made, each checked unless the viewer may not curate
// its term; accepting makes the checked ones as one change set, which one press undoes.

import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Alert, Button, Checkbox, Code, Group, Loader, Stack, Table, Text } from "@mantine/core";
import { EntityLink } from "../../components/EntityLink";
import { FormFooter } from "../../components/form/FormLayout";
import { usePendingPress } from "../../components/form/usePendingPress";
import { ListPager } from "../../components/list/ListTable";
import { useListPage } from "../../components/list/useListSortGroup";
import { ModalLayout } from "../../components/modal/ModalLayout";
import { RelationshipListCount } from "../../components/relationships/RelationshipListCount";
import {
  acceptTermEdges,
  fetchLatestTermEdgeSet,
  previewTermEdges,
  undoTermEdgeSet,
  type TermEdgeChangeSet,
  type TermEdgeMapping,
  type TermEdgePreview,
} from "../../api/termEdgeSets";

const T = "health-bulk-accept";
const message = (e: unknown) => (e instanceof Error ? e.message : String(e));
const keyOf = (m: TermEdgeMapping) => `${m.from_term_id}-${m.rel_type}-${m.to_term_id}`;

/** A mapping the preview lists: its tick, its two terms linked with the edge type between them (and
 * why this viewer may not make it), and the relationships it covers. */
function MappingRow({
  mapping,
  checked,
  onToggle,
}: {
  mapping: TermEdgeMapping;
  checked: boolean;
  onToggle: () => void;
}) {
  const { t } = useTranslation();
  const key = keyOf(mapping);
  return (
    <Table.Tr data-testid={`${T}-mapping-${key}`}>
      <Table.Td>
        <Checkbox
          checked={checked}
          disabled={mapping.refused !== null}
          onChange={onToggle}
          aria-label={t("contextHealth.bulkAcceptChoose", {
            from: mapping.from_name,
            to: mapping.to_name,
          })}
          data-testid={`${T}-choose-${key}`}
        />
      </Table.Td>
      <Table.Td>
        <EntityLink kind="term" id={mapping.from_term_id}>
          {mapping.from_name}
        </EntityLink>{" "}
        <Code>{mapping.rel_type}</Code>{" "}
        <EntityLink kind="term" id={mapping.to_term_id}>
          {mapping.to_name}
        </EntityLink>
        {mapping.refused !== null && (
          <Text size="xs" c="dimmed" data-testid={`${T}-refused-${key}`}>
            {mapping.refused}
          </Text>
        )}
      </Table.Td>
      <Table.Td ta="end">
        <RelationshipListCount
          count={mapping.relationships.length}
          relationships={mapping.relationships}
          testId={`${T}-covers-${key}`}
        />
      </Table.Td>
    </Table.Tr>
  );
}

/** The dialog's content: the preview, read when it opens, and the accept of what is checked. */
function Preview({
  relationships,
  onAccepted,
  onClose,
}: {
  relationships: string[];
  onAccepted: () => void;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const [preview, setPreview] = useState<TermEdgePreview | null>(null);
  const [left, setLeft] = useState<ReadonlySet<string>>(new Set());
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    previewTermEdges(relationships).then(
      (found) => live && setPreview(found),
      (e: unknown) => live && setError(message(e)),
    );
    return () => {
      live = false;
    };
  }, [relationships]);
  // REQ-2367: one page of the mappings is drawn; what is accepted is what is checked on every page,
  // which the accept button counts.
  const page = useListPage(preview?.mappings ?? [], `${T}-mappings`);
  const chosen = (preview?.mappings ?? []).filter((m) => m.refused === null && !left.has(keyOf(m)));
  const { busy, press } = usePendingPress(
    () => acceptTermEdges(chosen),
    (outcome) => (outcome.ok ? onAccepted() : setError(message(outcome.error))),
  );
  const toggle = (key: string) => {
    const next = new Set(left);
    if (!next.delete(key)) next.add(key);
    setLeft(next);
  };
  return (
    <Stack gap="sm">
      <Text size="sm">{t("contextHealth.bulkAcceptHint")}</Text>
      {error !== null && (
        <Alert color="red" p="xs" data-testid={`${T}-error`}>
          {error}
        </Alert>
      )}
      {preview === null && error === null && <Loader size="sm" />}
      {preview !== null && preview.mappings.length > 0 && (
        <>
          <Table withTableBorder fz="sm">
            <Table.Thead>
              <Table.Tr>
                <Table.Th />
                <Table.Th>{t("contextHealth.bulkAcceptEdge")}</Table.Th>
                <Table.Th ta="end">{t("contextHealth.bulkAcceptCovers")}</Table.Th>
              </Table.Tr>
            </Table.Thead>
            <Table.Tbody>
              {page.rows.map((m) => (
                <MappingRow
                  key={keyOf(m)}
                  mapping={m}
                  checked={m.refused === null && !left.has(keyOf(m))}
                  onToggle={() => toggle(keyOf(m))}
                />
              ))}
            </Table.Tbody>
          </Table>
          <ListPager state={page.state} />
        </>
      )}
      {preview !== null && preview.without_suggestion.length > 0 && (
        <Text size="xs" c="dimmed" data-testid={`${T}-without`}>
          {t("contextHealth.bulkAcceptWithout", { count: preview.without_suggestion.length })}
        </Text>
      )}
      <FormFooter
        onCancel={onClose}
        cancelProps={{ disabled: busy }}
        action={
          <Button
            size="sm"
            onClick={press}
            loading={busy}
            disabled={chosen.length === 0}
            data-testid={`${T}-accept`}
          >
            {t("contextHealth.bulkAccept", { count: chosen.length })}
          </Button>
        }
      />
    </Stack>
  );
}

/** The bulk accept of ``relationships`` (the uncovered ones the viewer reads), and the undo of the
 * latest one. ``onChanged``: the term edges changed, so the counts beside it are read again. */
export function BulkAcceptTermEdges({
  relationships,
  onChanged,
}: {
  relationships: string[];
  onChanged: () => void;
}) {
  const { t, i18n } = useTranslation();
  const [opened, setOpened] = useState(false);
  const [latest, setLatest] = useState<TermEdgeChangeSet | null>(null);
  const [error, setError] = useState<string | null>(null);
  const read = useCallback(
    () =>
      fetchLatestTermEdgeSet().then(
        (r) => setLatest(r.change_set),
        (e: unknown) => setError(message(e)),
      ),
    [],
  );
  useEffect(() => void read(), [read]);
  const changed = () => {
    setOpened(false);
    setError(null);
    void read();
    onChanged();
  };
  const { busy, press } = usePendingPress(
    () => (latest === null ? undefined : undoTermEdgeSet(latest.id)),
    (outcome) => {
      if (outcome.ok) changed();
      else setError(message(outcome.error));
    },
  );
  return (
    <Stack gap={4} data-testid={T}>
      {relationships.length > 0 && (
        <Group>
          <Button
            size="xs"
            variant="default"
            onClick={() => setOpened(true)}
            data-testid={`${T}-open`}
          >
            {t("contextHealth.bulkAcceptOpen")}
          </Button>
        </Group>
      )}
      {latest !== null && (
        <Group justify="space-between" wrap="nowrap" gap="sm">
          <Text size="xs" c="dimmed" data-testid={`${T}-latest`}>
            {t("contextHealth.bulkAcceptLatest", {
              count: latest.mappings.length,
              when: new Date(latest.made_at).toLocaleString(i18n.language),
            })}
          </Text>
          <Button
            size="xs"
            variant="default"
            onClick={press}
            loading={busy}
            data-testid={`${T}-undo`}
          >
            {t("contextHealth.bulkAcceptUndo")}
          </Button>
        </Group>
      )}
      {error !== null && (
        <Alert color="red" p="xs" data-testid={`${T}-undo-error`}>
          {error}
        </Alert>
      )}
      <ModalLayout
        confirmation
        opened={opened}
        onClose={() => setOpened(false)}
        title={t("contextHealth.bulkAcceptTitle")}
        size="lg"
        data-testid={`${T}-dialog`}
      >
        {opened && (
          <Preview
            relationships={relationships}
            onAccepted={changed}
            onClose={() => setOpened(false)}
          />
        )}
      </ModalLayout>
    </Stack>
  );
}
