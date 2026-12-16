// Copyright (c) 2026 Kenneth Stott
// Canary: 4b7e2d91-c6a3-4f58-8e0b-19d5a7c3f264
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2259: Context Health's cards, each built only from a signal already specified and each
// number linked to the page it counts, drawn as a link only for a viewer holding that page's right.

import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import {
  Alert,
  Button,
  Card,
  Code,
  Divider,
  Group,
  Loader,
  Progress,
  Stack,
  Text,
  Title,
} from "@mantine/core";
import { EntityLink, EntityPageLink } from "../../components/EntityLink";
import {
  draftTermFromDescription,
  fetchOntologyDrift,
  listGlossaryTerms,
  type OntologyDrift,
} from "../../api/glossary";
import { notifySuccess } from "../../lib/notifySuccess";
import {
  matchesTermFilters,
  NO_TERM_FILTERS,
  termListHref,
  type TermListFilters,
} from "../../components/admin/termListFilters";
import {
  fetchClassificationAwaiting,
  fetchColumnCoverage,
  fetchRelationshipConsistency,
  fetchSuspiciousRelationships,
  fetchTagsLost,
  type AwaitingTable,
  type ConsistencyTermEdge,
  type CoverageCounts,
  type RelationshipConsistency,
  type ScheduledRelationshipChecks,
  type SuspiciousRelationship,
  type TagLoss,
} from "../../api/contextViews";
import { RelationshipListCount } from "../../components/relationships/RelationshipListCount";
import {
  fetchEntities,
  fetchEntityBlocks,
  fetchEntityVetoes,
  type EntityKind,
  fetchUnresolvableTables,
  type VetoedPair,
  type VetoedRow,
} from "../../api/entities";
import { fetchReviewsDue, type DocumentReviewsDue } from "../../api/referenceLibrary";
import { fetchReview, fetchSyncing, type SyncEntry } from "../../api/syncing";
import { detailHref } from "../../components/list/useDetailParam";
import { REVIEWS_DUE_PARAM } from "../library/libraryParts";
import { inViewDomains, useViewDomains } from "../../lib/viewDomains";
import { inContextHealth } from "../../lib/internalDomains";
import { hasCapability } from "../../lib/capabilities";
import { useAuth } from "../../context/AuthContext";
import { BulkAcceptTermEdges } from "./BulkAcceptTermEdges";

/** A read a card shows: loading, its value, or the server's refusal in words. */
type Read<T> =
  { state: "loading" } | { state: "ready"; value: T } | { state: "failed"; error: string };

const message = (e: unknown) => (e instanceof Error ? e.message : String(e));

/** ``load``'s result, read again whenever ``seq`` changes: loading until the read for this
 * ``seq`` is in. */
function useRead<T>(load: () => Promise<T>, seq = 0): Read<T> {
  const [held, setHeld] = useState<{ seq: number; read: Read<T> } | null>(null);
  useEffect(() => {
    let live = true;
    load().then(
      (value) => live && setHeld({ seq, read: { state: "ready", value } }),
      (e: unknown) => live && setHeld({ seq, read: { state: "failed", error: message(e) } }),
    );
    return () => {
      live = false;
    };
  }, [load, seq]);
  return held === null || held.seq !== seq ? { state: "loading" } : held.read;
}

/** REQ-2259 (amended 2026-12-04): ``load`` of the navbar's narrowing (useViewDomains; null for
 * none), read again whenever the narrowing or ``seq`` changes: every card counts only the selected
 * domains, and clearing the filter counts everything the role reads. */
function useViewRead<T>(
  load: (within: ReadonlySet<string> | null) => Promise<T>,
  seq = 0,
): Read<T> {
  const within = useViewDomains();
  const bound = useCallback(() => load(within), [load, within]);
  return useRead(bound, seq);
}

function HealthCard({
  title,
  testId,
  children,
}: {
  title: string;
  testId: string;
  children: ReactNode;
}) {
  return (
    <Card withBorder padding="md" radius="md" data-testid={testId}>
      <Stack gap="xs">
        <Title order={5}>{title}</Title>
        {children}
      </Stack>
    </Card>
  );
}

/** The card's body once ``read`` is in: a loader until then, the refusal if it failed. */
function Body<T>({
  read,
  testId,
  children,
}: {
  read: Read<T>;
  testId: string;
  children: (value: T) => ReactNode;
}) {
  if (read.state === "loading") return <Loader size="xs" />;
  if (read.state === "failed") {
    return (
      <Alert color="red" p="xs" data-testid={`${testId}-error`}>
        {read.error}
      </Alert>
    );
  }
  return <>{children(read.value)}</>;
}

/** One counted signal: its label and its number, the number linked to ``href``. */
export function CountRow({
  label,
  count,
  href,
  testId,
}: {
  label: string;
  count: number;
  href: string;
  testId: string;
}) {
  return (
    <Group justify="space-between" wrap="nowrap" gap="sm">
      <Text size="sm">{label}</Text>
      <Text size="sm" fw={600}>
        <EntityPageLink href={href} testId={testId}>
          {count}
        </EntityPageLink>
      </Text>
    </Group>
  );
}

/** REQ-2259: each Terms count with the term list filters it counts: its link opens the Ontology
 * page's list under exactly these, and the count is the terms they show. */
const TERM_COUNTS = {
  agentVisible: { agentVisible: true },
  fromData: { status: ["approved"], grounding: "grounded" },
  noData: { status: ["approved"], grounding: "not_grounded" },
  drafts: { status: ["draft"] },
} satisfies Record<string, Partial<TermListFilters>>;

type TermCount = keyof typeof TERM_COUNTS;

async function termCounts(within: ReadonlySet<string> | null): Promise<Record<TermCount, number>> {
  // Every status, as the Ontology page's list reads them, of the domains in view.
  const terms = await listGlossaryTerms("", true, within === null ? null : [...within]);
  const counted = (key: TermCount) =>
    terms.filter((term) => matchesTermFilters(term, { ...NO_TERM_FILTERS, ...TERM_COUNTS[key] }))
      .length;
  return {
    agentVisible: counted("agentVisible"),
    fromData: counted("fromData"),
    noData: counted("noData"),
    drafts: counted("drafts"),
  };
}

const TERM_ROWS: { key: TermCount; label: string; testId: string }[] = [
  { key: "agentVisible", label: "contextHealth.termsAgentVisible", testId: "agent-visible" },
  { key: "fromData", label: "contextHealth.termsFromData", testId: "from-data" },
  { key: "noData", label: "contextHealth.termsNoData", testId: "no-data" },
  { key: "drafts", label: "contextHealth.termsDrafts", testId: "drafts" },
];

/** Terms visible to agents, approved and reaching data, approved but reaching none, drafts. */
export function TermsCard({ seq }: { seq: number }) {
  const { t } = useTranslation();
  const read = useViewRead(termCounts, seq);
  return (
    <HealthCard title={t("contextHealth.termsTitle")} testId="health-terms">
      <Body read={read} testId="health-terms">
        {(c) => (
          <Stack gap={4}>
            {TERM_ROWS.map((row) => (
              <CountRow
                key={row.key}
                label={t(row.label)}
                count={c[row.key]}
                href={termListHref(TERM_COUNTS[row.key])}
                testId={`health-terms-${row.testId}`}
              />
            ))}
          </Stack>
        )}
      </Body>
    </HealthCard>
  );
}

/** The height the uncovered columns list keeps, its rows scrolling inside it. */
const UNCOVERED_HEIGHT = 200;

/** REQ-1387 (COVERAGE STATES): the four counts, the uncovered split in two, in the card's order. */
const COVERAGE_ROWS: { key: keyof CoverageCounts; label: string; testId: string }[] = [
  { key: "covered", label: "contextHealth.coverageCovered", testId: "covered" },
  { key: "provisional", label: "contextHealth.coverageProvisional", testId: "provisional" },
  { key: "notModeled", label: "contextHealth.coverageNotModeled", testId: "not-modeled" },
  {
    key: "uncoveredDescribed",
    label: "contextHealth.coverageUncoveredDescribed",
    testId: "uncovered-described",
  },
  {
    key: "uncoveredUndescribed",
    label: "contextHealth.coverageUncoveredUndescribed",
    testId: "uncovered-undescribed",
  },
];

/** REQ-1387 (amended 2026-12-07, COVERAGE STATES): the ontology's coverage of the non-technical
 * columns in view -- covered, provisional, not modeled, uncovered described and undescribed -- the
 * percentage, compared with the operator's target only when one is set, and the uncovered columns,
 * each linked to its column. A described one is offered, to a holder of glossary_rw
 * (``canDraft``), as a draft property term whose definition is its description, in one action;
 * the steward confirms the draft as any other. The card is read again whenever ``seq`` changes. */
export function CoverageCard({
  canDraft,
  seq,
  onDrafted,
}: {
  canDraft: boolean;
  seq: number;
  onDrafted: () => void;
}) {
  const { t } = useTranslation();
  const read = useViewRead(fetchColumnCoverage, seq);
  const [drafting, setDrafting] = useState<string | null>(null);
  const [draftError, setDraftError] = useState<string | null>(null);
  const draft = async (tableId: number, column: string) => {
    setDrafting(`${tableId}.${column}`);
    setDraftError(null);
    try {
      const term = await draftTermFromDescription({ table_id: tableId, column_name: column });
      notifySuccess(t("contextHealth.coverageDrafted", { name: term.name }));
      onDrafted();
    } catch (e) {
      setDraftError(message(e));
    } finally {
      setDrafting(null);
    }
  };
  return (
    <HealthCard title={t("contextHealth.coverageTitle")} testId="health-coverage">
      <Body read={read} testId="health-coverage">
        {({ counts, percent, target, uncovered, hidden }) => (
          <Stack gap={4}>
            <Group justify="space-between" wrap="nowrap" gap="sm">
              <Text size="sm">{t("contextHealth.coveragePercent")}</Text>
              <Text size="sm" fw={600} data-testid="health-coverage-percent">
                {percent === null ? t("contextHealth.coverageNone") : `${percent}%`}
              </Text>
            </Group>
            {percent !== null && (
              <Progress
                value={percent}
                size="sm"
                color={target !== null && percent < target ? "orange" : "teal"}
                aria-label={t("contextHealth.coveragePercent")}
              />
            )}
            {target !== null && (
              <Text
                size="xs"
                c={percent !== null && percent < target ? "orange" : "dimmed"}
                data-testid="health-coverage-target"
              >
                {t("contextHealth.coverageTarget", { target })}
              </Text>
            )}
            <Text size="xs" c="dimmed">
              {t("contextHealth.coverageHelp")}
            </Text>
            {COVERAGE_ROWS.map((row) => (
              <Group key={row.key} justify="space-between" wrap="nowrap" gap="sm">
                <Text size="sm">{t(row.label)}</Text>
                <Text size="sm" fw={600} data-testid={`health-coverage-${row.testId}`}>
                  {counts[row.key]}
                </Text>
              </Group>
            ))}
            {uncovered.length > 0 && (
              <div
                style={{ maxHeight: UNCOVERED_HEIGHT, overflowY: "auto" }}
                data-testid="health-coverage-uncovered"
              >
                <Stack gap={2}>
                  {uncovered.map((c) => (
                    <Group
                      key={`${c.tableId}.${c.column}`}
                      justify="space-between"
                      wrap="nowrap"
                      gap="sm"
                    >
                      <Text size="xs" truncate="end">
                        <EntityLink
                          kind="column"
                          id={c.column}
                          table={c.tableId}
                          testId={`health-coverage-column-${c.tableId}-${c.column}`}
                        >
                          {`${c.tableRef}.${c.column}`}
                        </EntityLink>
                      </Text>
                      <Group gap="xs" wrap="nowrap">
                        <Text size="xs" c="dimmed">
                          {c.described
                            ? t("contextHealth.coverageDescribed")
                            : t("contextHealth.coverageUndescribed")}
                        </Text>
                        {canDraft && c.described && (
                          <Button
                            size="compact-xs"
                            variant="light"
                            loading={drafting === `${c.tableId}.${c.column}`}
                            disabled={drafting !== null}
                            onClick={() => void draft(c.tableId, c.column)}
                            data-testid={`health-coverage-draft-${c.tableId}-${c.column}`}
                          >
                            {t("contextHealth.coverageDraftTerm")}
                          </Button>
                        )}
                      </Group>
                    </Group>
                  ))}
                </Stack>
              </div>
            )}
            {draftError !== null && (
              <Alert color="red" p="xs" data-testid="health-coverage-draft-error">
                {draftError}
              </Alert>
            )}
            {hidden > 0 && (
              <Text size="xs" c="dimmed" data-testid="health-coverage-hidden">
                {t("contextViews.hiddenPlaces", { count: hidden })}
              </Text>
            )}
          </Stack>
        )}
      </Body>
    </HealthCard>
  );
}

/** REQ-1386: the grounding drift since the previous period, as the Ontology quality report has it. */
const DRIFT_REPORT = detailHref("reports", "ontology_quality");

export function DriftCard() {
  const { t } = useTranslation();
  const read = useViewRead<OntologyDrift>(fetchOntologyDrift);
  return (
    <HealthCard title={t("contextHealth.driftTitle")} testId="health-drift">
      <Body read={read} testId="health-drift">
        {(drift) =>
          drift.counts === null ? (
            // No commit to compare with is no history, never zero drift.
            <Text size="sm" c="dimmed" data-testid="health-drift-no-history">
              {t("contextHealth.driftNoHistory")}
            </Text>
          ) : (
            <Stack gap={4}>
              <CountRow
                label={t("contextHealth.driftLost")}
                count={drift.counts.lost}
                href={DRIFT_REPORT}
                testId="health-drift-lost"
              />
              <CountRow
                label={t("contextHealth.driftGained")}
                count={drift.counts.gained}
                href={DRIFT_REPORT}
                testId="health-drift-gained"
              />
              <CountRow
                label={t("contextHealth.driftNew")}
                count={drift.counts.new}
                href={DRIFT_REPORT}
                testId="health-drift-new"
              />
            </Stack>
          )
        }
      </Body>
    </HealthCard>
  );
}

const total = (rows: { awaiting: number }[], hidden: number) =>
  rows.reduce((n, r) => n + r.awaiting, hidden);

/** Classification detections no one has accepted or rejected, per table the viewer reads. */
export function ClassificationCard() {
  const { t } = useTranslation();
  const read = useViewRead<{ tables: AwaitingTable[]; hidden: number }>(
    fetchClassificationAwaiting,
  );
  return (
    <HealthCard title={t("contextHealth.classificationTitle")} testId="health-classification">
      <Body read={read} testId="health-classification">
        {({ tables, hidden }) => (
          <Stack gap={4}>
            <CountRow
              label={t("contextHealth.classificationAwaiting")}
              count={total(tables, hidden)}
              href="/context/classification"
              testId="health-classification-total"
            />
            {tables.map((row) => (
              <Group key={row.tableId} justify="space-between" wrap="nowrap" gap="sm">
                <Text size="xs" truncate="end">
                  {/* Decisions are made on the table's latest profile, on its Quality tab. */}
                  <EntityLink
                    kind="profile"
                    id={row.tableId}
                    table={row.tableId}
                    testId={`health-classification-table-${row.tableId}`}
                  >
                    {row.tableRef}
                  </EntityLink>
                </Text>
                <Text size="xs">{row.awaiting}</Text>
              </Group>
            ))}
            {hidden > 0 && (
              <Text size="xs" c="dimmed" data-testid="health-classification-hidden">
                {t("contextViews.hiddenPlaces", { count: hidden })}
              </Text>
            )}
          </Stack>
        )}
      </Body>
    </HealthCard>
  );
}

/** REQ-2208: the documents whose citations hold review items. */
export function DocumentsCard() {
  const { t } = useTranslation();
  const read = useViewRead<{ documents: DocumentReviewsDue[] }>(fetchReviewsDue);
  return (
    <HealthCard title={t("contextHealth.documentsTitle")} testId="health-documents">
      <Body read={read} testId="health-documents">
        {({ documents }) => (
          <Stack gap={4}>
            <CountRow
              label={t("contextHealth.documentsDue")}
              count={documents.length}
              href={`/context/documents?${REVIEWS_DUE_PARAM}=1`}
              testId="health-documents-total"
            />
            {documents.map((d) => (
              <Group key={d.id} justify="space-between" wrap="nowrap" gap="sm">
                <Text size="xs" truncate="end">
                  <EntityLink kind="document" id={d.id} testId={`health-documents-${d.id}`}>
                    {d.title}
                  </EntityLink>
                </Text>
                <Text size="xs">{t("contextHealth.documentsReviews", { count: d.reviews })}</Text>
              </Group>
            ))}
          </Stack>
        )}
      </Body>
    </HealthCard>
  );
}

/** One confirmed loss: the column and the tag it lost, the term it left, who confirmed it and when. */
function TagLossRow({ loss, index }: { loss: TagLoss; index: number }) {
  const { t, i18n } = useTranslation();
  const when = new Date(loss.confirmedAt).toLocaleDateString(i18n.language);
  return (
    <Stack gap={0} data-testid={`health-tags-lost-${index}`}>
      <Group justify="space-between" wrap="nowrap" gap="sm">
        <Text size="xs" truncate="end">
          <EntityLink
            kind="column"
            id={loss.column}
            table={loss.tableId}
            testId={`health-tags-lost-column-${index}`}
          >
            {`${loss.tableRef}.${loss.column}`}
          </EntityLink>
        </Text>
        <Text size="xs">
          <EntityLink kind="tag" id={loss.tag} testId={`health-tags-lost-tag-${index}`}>
            {loss.tag}
          </EntityLink>
        </Text>
      </Group>
      <Text size="xs" c="dimmed" truncate="end">
        {t("contextHealth.tagsLostTerm")}{" "}
        {loss.termId === null ? (
          // The term is gone: its name is all the record keeps.
          <span data-testid={`health-tags-lost-term-${index}`}>{loss.term}</span>
        ) : (
          <EntityLink kind="term" id={loss.termId} testId={`health-tags-lost-term-${index}`}>
            {loss.term}
          </EntityLink>
        )}
        {" · "}
        {loss.confirmedBy === null
          ? t("contextHealth.tagsLostOn", { when })
          : t("contextHealth.tagsLostByOn", { who: loss.confirmedBy, when })}
      </Text>
    </Stack>
  );
}

/** REQ-2259, REQ-2145: the tag losses confirmed this period -- the drift card's period -- each
 * listed when on a column the viewer reads, the rest counted. */
export function TagsLostCard() {
  const { t } = useTranslation();
  const read = useViewRead(fetchTagsLost);
  return (
    <HealthCard title={t("contextHealth.tagsLostTitle")} testId="health-tags-lost">
      <Body read={read} testId="health-tags-lost">
        {({ count, losses, hidden }) => (
          <Stack gap={4}>
            <CountRow
              label={t("contextHealth.tagsLostCount")}
              count={count}
              href="/context/tags"
              testId="health-tags-lost-total"
            />
            {losses.map((loss, i) => (
              <TagLossRow key={i} loss={loss} index={i} />
            ))}
            {hidden > 0 && (
              <Text size="xs" c="dimmed" data-testid="health-tags-lost-hidden">
                {t("contextViews.hiddenPlaces", { count: hidden })}
              </Text>
            )}
          </Stack>
        )}
      </Body>
    </HealthCard>
  );
}

/** The differences an entry has waiting: a catalog read for them, or why it could not be read. An
 * entry that is not a data catalog, or names no role, has none to read (syncing_router). */
type Waiting =
  { kind: "none" } | { kind: "count"; total: number } | { kind: "failed"; error: string };

async function waitingOf(entry: SyncEntry, within: ReadonlySet<string> | null): Promise<Waiting> {
  if (entry.type !== "data_catalog" || entry.role === null) return { kind: "none" };
  try {
    return { kind: "count", total: (await fetchReview(entry.id, within)).total };
  } catch (e) {
    return { kind: "failed", error: message(e) };
  }
}

/** The entries working with a domain in view (an entry of no domain under every narrowing), each
 * with its differences of the domains in view waiting (REQ-2259, amended 2026-12-04); none of the
 * system domains only (REQ-1387, amended 2026-12-15). */
async function syncRows(
  within: ReadonlySet<string> | null,
): Promise<{ entry: SyncEntry; waiting: Waiting }[]> {
  const { entries } = await fetchSyncing();
  return Promise.all(
    entries
      .filter((entry) => inContextHealth(entry.domains) && inViewDomains(within, entry.domains))
      .map(async (entry) => ({ entry, waiting: await waitingOf(entry, within) })),
  );
}

const SYNC = "/context/sync";

function LastRun({ entry }: { entry: SyncEntry }) {
  const { t } = useTranslation();
  const run = entry.last_run;
  if (run === null) {
    return (
      <Text size="xs" c="dimmed">
        {t("contextHealth.syncNoRun")}
      </Text>
    );
  }
  return (
    <Text size="xs" c={run.ok ? undefined : "red"} data-testid={`health-sync-run-${entry.id}`}>
      {run.ok
        ? t("contextHealth.syncRunOk", { count: run.total_published })
        : t("contextHealth.syncRunFailed", { count: run.errors.length })}
    </Text>
  );
}

/** REQ-2247: per catalog, the differences waiting, the last sync and its failures. Drawn only for a
 * viewer holding Context Sync's right: every read behind it asks it. */
export function SyncCard() {
  const { t } = useTranslation();
  const read = useViewRead(syncRows);
  return (
    <HealthCard title={t("contextHealth.syncTitle")} testId="health-sync">
      <Body read={read} testId="health-sync">
        {(rows) =>
          rows.length === 0 ? (
            <Text size="sm" c="dimmed" data-testid="health-sync-none">
              {t("contextHealth.syncNone")}
            </Text>
          ) : (
            <Stack gap="xs">
              {rows.map(({ entry, waiting }) => (
                <Stack key={entry.id} gap={0} data-testid={`health-sync-${entry.id}`}>
                  <Group justify="space-between" wrap="nowrap" gap="sm">
                    <Text size="sm" fw={600} truncate="end">
                      {entry.id}
                    </Text>
                    {waiting.kind === "count" && (
                      <Text size="sm">
                        <EntityPageLink href={SYNC} testId={`health-sync-waiting-${entry.id}`}>
                          {t("contextHealth.syncWaiting", { count: waiting.total })}
                        </EntityPageLink>
                      </Text>
                    )}
                  </Group>
                  <Text size="xs" c="dimmed">
                    {t(`syncingTab.direction_${entry.direction}`)}
                  </Text>
                  <LastRun entry={entry} />
                  {waiting.kind === "failed" && (
                    <Text size="xs" c="red" data-testid={`health-sync-failed-${entry.id}`}>
                      {waiting.error}
                    </Text>
                  )}
                </Stack>
              ))}
            </Stack>
          )
        }
      </Body>
    </HealthCard>
  );
}

/** One row of a vetoed pair: its name, then where its identifier is held and its value. */
function vetoedRowText(row: VetoedRow): string {
  const where = `${row.source_table}.${row.source_column} = ${row.raw_value}`;
  return row.name === null ? where : `${row.name} (${where})`;
}

function VetoRow({ veto, index }: { veto: VetoedPair; index: number }) {
  const { t } = useTranslation();
  return (
    <Stack gap={0} data-testid={`health-vetoes-pair-${index}`}>
      <Text size="sm" fw={500}>
        {t("contextHealth.vetoesPair", {
          entity: veto.entity,
          domain: veto.domain_id,
          kind: veto.key_space,
        })}
      </Text>
      {veto.rows.map((row, i) => (
        <Text key={i} size="xs" c="dimmed">
          {vetoedRowText(row)}
        </Text>
      ))}
    </Stack>
  );
}

/** REQ-2373: each pair of rows of one domain an identifier conflict keeps apart, with both rows
 * and both identifiers, listed when in a domain the viewer reaches; the rest counted. */
export function VetoesCard() {
  const { t } = useTranslation();
  const read = useViewRead(fetchEntityVetoes);
  return (
    <HealthCard title={t("contextHealth.vetoesTitle")} testId="health-vetoes">
      <Body read={read} testId="health-vetoes">
        {({ vetoes, hidden_count }) => (
          <Stack gap={4}>
            <Group justify="space-between" wrap="nowrap" gap="sm">
              <Text size="sm">{t("contextHealth.vetoesCount")}</Text>
              <Text size="sm" fw={600} data-testid="health-vetoes-total">
                {vetoes.length + hidden_count}
              </Text>
            </Group>
            {vetoes.map((veto, i) => (
              <VetoRow key={i} veto={veto} index={i} />
            ))}
            {hidden_count > 0 && (
              <Text size="xs" c="dimmed" data-testid="health-vetoes-hidden">
                {t("contextViews.hiddenPlaces", { count: hidden_count })}
              </Text>
            )}
          </Stack>
        )}
      </Body>
    </HealthCard>
  );
}

/** REQ-2374: each block of an entity's rows past its block size limit, which fuzzy matching
 * never compares, with its key, value and size, listed when in a domain the viewer reaches; the
 * rest counted. */
export function OversizedBlocksCard() {
  const { t } = useTranslation();
  const read = useViewRead(fetchEntityBlocks);
  return (
    <HealthCard title={t("contextHealth.blocksTitle")} testId="health-blocks">
      <Body read={read} testId="health-blocks">
        {({ blocks, hidden_count }) => (
          <Stack gap={4}>
            <Group justify="space-between" wrap="nowrap" gap="sm">
              <Text size="sm">{t("contextHealth.blocksCount")}</Text>
              <Text size="sm" fw={600} data-testid="health-blocks-total">
                {blocks.length + hidden_count}
              </Text>
            </Group>
            {blocks.map((block, i) => (
              <Stack key={i} gap={0} data-testid={`health-blocks-block-${i}`}>
                <Text size="sm" fw={500}>
                  {t("contextHealth.blocksBlock", {
                    entity: block.entity,
                    domain: block.domain_id,
                    key: block.block_key,
                    value: block.block_value,
                  })}
                </Text>
                <Text size="xs" c="dimmed">
                  {t("contextHealth.blocksSize", { size: block.size, limit: block.size_limit })}
                </Text>
              </Stack>
            ))}
            {hidden_count > 0 && (
              <Text size="xs" c="dimmed" data-testid="health-blocks-hidden">
                {t("contextViews.hiddenPlaces", { count: hidden_count })}
              </Text>
            )}
          </Stack>
        )}
      </Body>
    </HealthCard>
  );
}

/** A finding's offending value or cycle as text: a cycle's rows joined by arrows. */
function sampleText(value: unknown): string {
  return Array.isArray(value) ? value.map(String).join(" → ") : String(value);
}

function SuspiciousRow({ item, index }: { item: SuspiciousRelationship; index: number }) {
  const { t } = useTranslation();
  return (
    <Stack gap={0} data-testid={`health-relationships-finding-${index}`}>
      <Text size="sm" fw={500}>
        {t(`contextHealth.relationshipsCheck_${item.check}`, {
          name: item.name,
          kinds: item.kinds.join(", "),
          count: item.count,
        })}
      </Text>
      <Group gap="xs">
        {item.relationships.map((rid) => (
          <EntityLink
            key={rid}
            kind="relationship"
            id={rid}
            testId={`health-relationships-finding-${index}-${rid}`}
          >
            {rid}
          </EntityLink>
        ))}
      </Group>
      {item.sample.length > 0 && (
        <Text size="xs" c="dimmed">
          {item.sample.map(sampleText).join("; ")}
          {item.count > item.sample.length &&
            ` ${t("contextHealth.relationshipsMore", { count: item.count - item.sample.length })}`}
        </Text>
      )}
    </Stack>
  );
}

/** A term edge the consistency counts list: its two terms linked, its type between them. */
function TermEdgeRow({ edge, testId }: { edge: ConsistencyTermEdge; testId: string }) {
  return (
    <Text size="xs" data-testid={testId}>
      <EntityLink kind="term" id={edge.from_term_id}>
        {edge.from_name}
      </EntityLink>{" "}
      <Code>{edge.rel_type}</Code>{" "}
      <EntityLink kind="term" id={edge.to_term_id}>
        {edge.to_name}
      </EntityLink>
    </Text>
  );
}

/** A counted signal of the consistency section: its label and its number, unlinked. */
function CountLine({ label, count, testId }: { label: string; count: number; testId: string }) {
  return (
    <Group justify="space-between" wrap="nowrap" gap="sm">
      <Text size="sm">{label}</Text>
      <Text size="sm" fw={600} data-testid={testId}>
        {count}
      </Text>
    </Group>
  );
}

/** REQ-2371 (amended 2026-12-03, kind checks run on demand and on a schedule): the findings the
 * latest scheduled run counted, every check together, or that none has run yet. */
function ScheduledChecksRow({ scheduled }: { scheduled: ScheduledRelationshipChecks | null }) {
  const { t, i18n } = useTranslation();
  if (scheduled === null)
    return (
      <Text size="xs" c="dimmed" data-testid="health-relationships-scheduled-none">
        {t("contextHealth.relationshipsScheduledNone")}
      </Text>
    );
  const when = new Date(scheduled.ran_at).toLocaleString(i18n.language);
  const total = Object.values(scheduled.counts).reduce((sum, n) => sum + n, 0);
  return (
    <Group justify="space-between" wrap="nowrap" gap="sm">
      <Text size="sm">{t("contextHealth.relationshipsScheduled", { when })}</Text>
      <Text size="sm" fw={600} data-testid="health-relationships-scheduled">
        {total}
      </Text>
    </Group>
  );
}

function TermEdgeList({
  label,
  edges,
  testId,
}: {
  label: string;
  edges: ConsistencyTermEdge[];
  testId: string;
}) {
  return (
    <Stack gap={2}>
      <CountLine label={label} count={edges.length} testId={`${testId}-total`} />
      {edges.map((edge, i) => (
        <TermEdgeRow key={i} edge={edge} testId={`${testId}-${i}`} />
      ))}
    </Stack>
  );
}

/** REQ-2281 rules 7 and 8: the uncovered table relationships per pair of terms, counted at the
 * most specific pair and summed for broader concepts, each count opening its list; the term edges
 * no table relationship states; the term edges between entities with no entity edges; what waits
 * on approval; and the keyed entities, counted as keyed. */
function ConsistencySection({
  c,
  onChanged,
}: {
  c: RelationshipConsistency;
  /** The term edges changed: the counts are read again. */
  onChanged: () => void;
}) {
  const { t } = useTranslation();
  const { capabilities } = useAuth();
  const T = "health-consistency";
  const listed = useMemo(
    () =>
      [
        ...new Set(c.uncovered.pairs.filter((p) => p.specific).flatMap((p) => p.relationships)),
      ].sort(),
    [c.uncovered.pairs],
  );
  return (
    <Stack gap={6} data-testid={T}>
      <Divider />
      <Stack gap={2}>
        <Group justify="space-between" wrap="nowrap" gap="sm">
          <Text size="sm">{t("contextHealth.relationshipsUncovered")}</Text>
          <RelationshipListCount
            count={c.uncovered.count}
            relationships={listed}
            testId={`${T}-uncovered-total`}
          />
        </Group>
        {c.uncovered.pairs.map((p) => {
          const key = `${p.terms[0]}-${p.terms[1]}`;
          return (
            <Group key={key} justify="space-between" wrap="nowrap" gap="sm" pl="sm">
              <Text size="xs" truncate="end" data-testid={`${T}-pair-${key}`}>
                {t(
                  p.specific
                    ? "contextHealth.relationshipsPair"
                    : "contextHealth.relationshipsPairRolledUp",
                  {
                    from: p.names[0],
                    to: p.names[1],
                  },
                )}
              </Text>
              <RelationshipListCount
                count={p.count}
                relationships={p.relationships}
                testId={`${T}-pair-${key}-count`}
              />
            </Group>
          );
        })}
      </Stack>
      {hasCapability(capabilities, "glossary_rw") && (
        <BulkAcceptTermEdges relationships={listed} onChanged={onChanged} />
      )}
      <TermEdgeList
        label={t("contextHealth.relationshipsUnstated")}
        edges={c.unstated}
        testId={`${T}-unstated`}
      />
      <TermEdgeList
        label={t("contextHealth.relationshipsNoEntityEdges")}
        edges={c.no_entity_edges}
        testId={`${T}-no-entity-edges`}
      />
      <Group justify="space-between" wrap="nowrap" gap="sm">
        <Text size="sm">{t("contextHealth.relationshipsWaiting")}</Text>
        <RelationshipListCount
          count={c.waiting.count}
          relationships={c.waiting.relationships}
          testId={`${T}-waiting`}
        />
      </Group>
      <TermEdgeList
        label={t("contextHealth.relationshipsProposed")}
        edges={c.proposed}
        testId={`${T}-proposed`}
      />
      <Stack gap={2}>
        <CountLine
          label={t("contextHealth.relationshipsKeyed")}
          count={c.keyed.length}
          testId={`${T}-keyed-total`}
        />
        {c.keyed.length > 0 && (
          <Text size="xs" c="dimmed" data-testid={`${T}-keyed`}>
            {c.keyed.join(", ")}
          </Text>
        )}
      </Stack>
    </Stack>
  );
}

async function relationshipHealth(within: ReadonlySet<string> | null) {
  const [checks, consistency] = await Promise.all([
    fetchSuspiciousRelationships(within),
    fetchRelationshipConsistency(within),
  ]);
  return { ...checks, consistency };
}

/** REQ-2371 (amended 2026-12-03): the suspicious relationships -- a Cypher name whose
 * relationships disagree on kind, a lookup whose keys do not hold, a cycle in a hierarchy, a child
 * with two parents in a many-to-one hierarchy, a one-to-one whose values repeat, an identity
 * between two terms' tables (REQ-2281 rule 9) or one whose ends' names disagree -- each linking to
 * its relationships; the data checks over what the viewer does not read are counted. REQ-2281
 * rules 7 and 8: then the consistency counts (:func:`ConsistencySection`). */
export function SuspiciousRelationshipsCard() {
  const { t } = useTranslation();
  const [seq, setSeq] = useState(0);
  const read = useViewRead(relationshipHealth, seq);
  return (
    <HealthCard title={t("contextHealth.relationshipsTitle")} testId="health-relationships">
      <Body read={read} testId="health-relationships">
        {({ suspicious, unread, scheduled, consistency }) => (
          <Stack gap={4}>
            <Group justify="space-between" wrap="nowrap" gap="sm">
              <Text size="sm">{t("contextHealth.relationshipsCount")}</Text>
              <Text size="sm" fw={600} data-testid="health-relationships-total">
                {suspicious.length}
              </Text>
            </Group>
            <ScheduledChecksRow scheduled={scheduled} />
            {suspicious.map((item, i) => (
              <SuspiciousRow key={i} item={item} index={i} />
            ))}
            {unread > 0 && (
              <Text size="xs" c="dimmed" data-testid="health-relationships-unread">
                {t("contextHealth.relationshipsUnread", { count: unread })}
              </Text>
            )}
            <ConsistencySection c={consistency} onChanged={() => setSeq((n) => n + 1)} />
          </Stack>
        )}
      </Body>
    </HealthCard>
  );
}

/** REQ-2281 (amended 2026-12-03): the entities by kind. A keyed entity is recognized by its
 * authoritative source's key, with no matching step, so it is counted as keyed, never as unresolved
 * or suspicious. */
const ENTITY_KINDS: { kind: EntityKind; label: string }[] = [
  { kind: "resolved", label: "contextHealth.entitiesResolved" },
  { kind: "keyed", label: "contextHealth.entitiesKeyed" },
];

/** The entities of the domains in view -- an entity's are its class term's (REQ-2281, amended
 * 2026-12-04) -- by kind, none of the system domains only (REQ-1387, amended 2026-12-15). The list
 * is every entity, so it is narrowed here. */
async function entityKindCounts(
  within: ReadonlySet<string> | null,
): Promise<Record<EntityKind, number>> {
  const { entities } = await fetchEntities();
  const viewed = entities.filter(
    (e) => inContextHealth(e.domains) && inViewDomains(within, e.domains),
  );
  return {
    resolved: viewed.filter((e) => e.kind === "resolved").length,
    keyed: viewed.filter((e) => e.kind === "keyed").length,
  };
}

export function EntitiesCard() {
  const { t } = useTranslation();
  const read = useViewRead(entityKindCounts);
  return (
    <HealthCard title={t("contextHealth.entitiesTitle")} testId="health-entities">
      <Body read={read} testId="health-entities">
        {(counts) => (
          <Stack gap={4}>
            {ENTITY_KINDS.map(({ kind, label }) => (
              <CountRow
                key={kind}
                label={t(label)}
                count={counts[kind]}
                href="/context/entities"
                testId={`health-entities-${kind}`}
              />
            ))}
          </Stack>
        )}
      </Body>
    </HealthCard>
  );
}

/** REQ-2281 (amended 2026-12-02): each table feeding an entity whose rows cannot be located,
 * having no key, declared or inferred -- unresolvable until it declares one -- listed when in a
 * domain the viewer reaches; the rest counted. */
export function UnresolvableCard() {
  const { t } = useTranslation();
  const read = useViewRead(fetchUnresolvableTables);
  return (
    <HealthCard title={t("contextHealth.unresolvableTitle")} testId="health-unresolvable">
      <Body read={read} testId="health-unresolvable">
        {({ tables, hidden_count }) => (
          <Stack gap={4}>
            <Group justify="space-between" wrap="nowrap" gap="sm">
              <Text size="sm">{t("contextHealth.unresolvableCount")}</Text>
              <Text size="sm" fw={600} data-testid="health-unresolvable-total">
                {tables.length + hidden_count}
              </Text>
            </Group>
            {tables.map((table, i) => (
              <Text key={i} size="xs" data-testid={`health-unresolvable-table-${i}`}>
                {t("contextHealth.unresolvableTable", {
                  entity: table.entity,
                  domain: table.domain_id,
                  table: table.table_name,
                  columns: table.columns.join(", "),
                })}
              </Text>
            ))}
            {hidden_count > 0 && (
              <Text size="xs" c="dimmed" data-testid="health-unresolvable-hidden">
                {t("contextViews.hiddenPlaces", { count: hidden_count })}
              </Text>
            )}
          </Stack>
        )}
      </Body>
    </HealthCard>
  );
}
