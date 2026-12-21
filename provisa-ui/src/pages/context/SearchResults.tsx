// Copyright (c) 2026 Kenneth Stott
// Canary: 3f6649da-05d5-47e0-a774-72b7f2647e27
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2282 (A SEARCH PAGE): a search's results and the columns it could not search, as the Search
// page lists them; while it runs, the sources still searching, and the results that arrived after
// those shown (SEARCH STREAMS BY DATABASE).

import { Fragment } from "react";
import { useTranslation } from "react-i18next";
import { Badge, Button, Group, Highlight, Loader, Table, Text } from "@mantine/core";
import {
  NOT_SEARCHED_REASONS,
  keywordsOf,
  type Correction,
  type HitDocument,
  type NotSearched,
  type SearchColumn,
  type SearchHit,
  type SearchMention,
  type SearchSource,
} from "../../api/searchText";
import { EntityLink, EntityPageLink } from "../../components/EntityLink";
import { CancelButton } from "../../components/form/CancelButton";
import { entityRowHref } from "../../components/graph3d/nodeHref";
import { ListCell } from "../../components/list/ListCell";
import { ListRow } from "../../components/list/ListTable";
import { SortGroupTable } from "../../components/list/SortGroupTable";
import type { StreamedSearch, UnfinishedSource } from "./useStreamedSearch";

/** A source by its name; the document library by the page's. */
function useSourceName() {
  const { t } = useTranslation();
  return (source: SearchSource) => source ?? t("searchPage.library");
}

/** While a search runs, the sources still searching and Cancel; then that it was cancelled. Above
 *  the list, the results that arrived after those shown, to show when the reader chooses. */
export function SearchProgress({ search }: { search: StreamedSearch }) {
  const { t } = useTranslation();
  const name = useSourceName();
  return (
    <>
      <Corrections corrected={search.corrected} />
      {search.state === "searching" && (
        <Group gap="xs" mb="xs" data-testid="search-running">
          <Loader size="xs" />
          <Text size="sm">
            {search.running === null || search.running.length === 0
              ? t("searchPage.searching")
              : t("searchPage.running", { sources: search.running.map(name).join(", ") })}
          </Text>
          <CancelButton onClick={search.cancel} testId="search-cancel" />
        </Group>
      )}
      {search.state === "cancelled" && (
        <Text size="sm" c="dimmed" mb="xs" data-testid="search-cancelled">
          {t("searchPage.cancelled")}
        </Text>
      )}
      {search.waiting > 0 && (
        <Button
          size="xs"
          variant="light"
          mb="xs"
          onClick={search.showWaiting}
          data-testid="search-new-results"
        >
          {t("searchPage.newResults", { count: search.waiting })}
        </Button>
      )}
    </>
  );
}

/** Each word of the question that was searched for as a name close to it as well (REQ-2282,
 *  KEYWORD SEARCH), with those names. */
function Corrections({ corrected }: { corrected: readonly Correction[] }) {
  const { t } = useTranslation();
  const byWord = new Map<string, string[]>();
  for (const c of corrected) byWord.set(c.typed, [...(byWord.get(c.typed) ?? []), c.name]);
  return (
    <>
      {[...byWord].map(([typed, names]) => (
        <Text key={typed} size="sm" c="dimmed" mb="xs" data-testid="search-corrected">
          {t("searchPage.corrected", { typed, names: names.join(", ") })}
        </Text>
      ))}
    </>
  );
}

const placeText = (p: { domain: string; table: string; column: string }) =>
  `${p.domain} · ${p.table} · ${p.column}`;

/** A library document's result: its document and its section, by heading or else by page
 *  (REQ-2282, amended 2026-12-17). */
function documentText(document: HitDocument, pageLabel: (page: number) => string): string {
  const section = document.heading ?? (document.page === null ? null : pageLabel(document.page));
  return [document.title, section].filter((part) => part !== null).join(" · ");
}

/** A result's domain, table and column, each a link to its own page; a document's result names its
 *  document and section. */
function HitPlace({ hit, column }: { hit: SearchHit; column: SearchColumn | undefined }) {
  const { t } = useTranslation();
  if (hit.document !== undefined)
    return (
      <Text size="sm" component="span" data-testid="search-document">
        {documentText(hit.document, (page) => t("searchPage.page", { page }))}
      </Text>
    );
  // Untagged since the search's columns were read: its names, without their pages.
  if (column === undefined) return <>{placeText(hit)}</>;
  return (
    <Text size="sm" component="span">
      <EntityLink kind="domain" id={column.domainId}>
        {hit.domain}
      </EntityLink>
      {" · "}
      <EntityLink kind="table" id={column.tableId}>
        {hit.table}
      </EntityLink>
      {" · "}
      <EntityLink kind="column" id={column.physicalColumn} table={column.tableId}>
        {hit.column}
      </EntityLink>
    </Text>
  );
}

const ENTITY = "text:entity:";
const TERM = "text:term";

/** The mentions shown: entities and glossary terms, each once. The names of registered tables and
 *  columns a text holds are no entities. */
function shownMentions(mentions: readonly SearchMention[]): SearchMention[] {
  const seen = new Set<string>();
  return mentions.filter((m) => {
    if (!m.entity.startsWith(ENTITY) && m.entity !== TERM) return false;
    const id = `${m.entity}:${m.key}`;
    if (seen.has(id)) return false;
    seen.add(id);
    return true;
  });
}

function HitMentions({ mentions }: { mentions: readonly SearchMention[] }) {
  return (
    <Text size="sm" component="span">
      {shownMentions(mentions).map((m, i) => (
        <Fragment key={`${m.entity}:${m.key}`}>
          {i > 0 && ", "}
          {m.entity === TERM ? (
            <EntityLink kind="term" id={m.key} testId="search-mention">
              {m.name}
            </EntityLink>
          ) : (
            <EntityPageLink
              href={entityRowHref(m.entity.slice(ENTITY.length), m.key)}
              inherit
              testId="search-mention"
            >
              {m.name}
            </EntityPageLink>
          )}
        </Fragment>
      ))}
    </Text>
  );
}

/** The results, in the order search_text gives them until a column is sorted. */
export function SearchResults({
  hits,
  question,
  corrected,
  columnOf,
  openId,
  onOpen,
}: {
  hits: SearchHit[];
  question: string;
  /** The names words of the question were corrected to, looked for as those words. */
  corrected: readonly Correction[];
  columnOf: (place: { domain: string; table: string; column: string }) => SearchColumn | undefined;
  openId: string | null;
  onOpen: (hit: SearchHit) => void;
}) {
  const { t } = useTranslation();
  const words = keywordsOf(question, corrected);
  const byKeyword = (hit: SearchHit) => {
    // With no meaning to it, a result was found by its words; one found by meaning was found by
    // keyword too where its text holds one of them (the snippet is cut around the first).
    const text = hit.snippet.toLowerCase();
    return !hit.byMeaning || words.some((w) => text.includes(w));
  };
  const foundBy = (hit: SearchHit) => [
    ...(hit.byMeaning ? [t("searchPage.meaning")] : []),
    ...(byKeyword(hit) ? [t("searchPage.keyword")] : []),
  ];
  return (
    <SortGroupTable
      testPrefix="search"
      testId="search-results"
      rows={hits}
      columns={[
        {
          key: "place",
          label: t("searchPage.columnPlace"),
          sortValue: (h) =>
            h.document === undefined
              ? placeText(h)
              : documentText(h.document, (page) => t("searchPage.page", { page })),
        },
        { key: "text", label: t("searchPage.columnText"), sortValue: (h) => h.snippet },
        {
          key: "foundBy",
          label: t("searchPage.columnFoundBy"),
          sortValue: (h) => foundBy(h).join(", "),
        },
        {
          key: "entities",
          label: t("searchPage.columnEntities"),
          sortValue: (h) =>
            shownMentions(h.mentions)
              .map((m) => m.name)
              .join(", "),
        },
      ]}
      headers={[
        { col: "text" },
        { col: "place" },
        { col: "foundBy", hide: 1 },
        { col: "entities", hide: 2 },
      ]}
      colSpan={4}
      rowKey={(h) => h.id}
      empty={t("searchPage.nothingFound")}
      emptyTestId="search-empty"
      render={(hit) => (
        <ListRow
          key={hit.id}
          testId="search-hit"
          selected={hit.id === openId}
          onClick={() => onOpen(hit)}
        >
          <Table.Td>
            <ListCell text={hit.snippet}>
              <Highlight highlight={words} size="sm" component="span" data-testid="search-snippet">
                {hit.snippet}
              </Highlight>
            </ListCell>
          </Table.Td>
          <Table.Td>
            <HitPlace hit={hit} column={columnOf(hit)} />
          </Table.Td>
          <Table.Td>
            <Group gap={4} wrap="nowrap">
              {foundBy(hit).map((label) => (
                <Badge key={label} size="sm" variant="light" data-testid="search-found-by">
                  {label}
                </Badge>
              ))}
            </Group>
          </Table.Td>
          <Table.Td>
            <HitMentions mentions={hit.mentions} />
          </Table.Td>
        </ListRow>
      )}
    />
  );
}

/** A row of what the search did not search: a column, or a whole source that never answered. */
interface Skipped {
  place: string;
  reason: string;
}

/** The columns the search could not read, and the sources that never answered, each with why. */
export function SkippedColumns({
  skipped,
  unfinished,
}: {
  skipped: NotSearched[];
  unfinished: UnfinishedSource[];
}) {
  const { t } = useTranslation();
  const name = useSourceName();
  // A reason this build of the UI has no words for is shown in the server's.
  const reason = (s: NotSearched) =>
    s.reason in NOT_SEARCHED_REASONS ? t(NOT_SEARCHED_REASONS[s.reason]) : s.reason;
  const rows: Skipped[] = [
    ...unfinished.map((u) => ({
      place: name(u.source),
      reason: t(`searchPage.reason.${u.reason}`),
    })),
    ...skipped.map((s) => ({ place: placeText(s), reason: reason(s) })),
  ];
  return (
    <>
      <Text fw={600} size="sm" mt="md" mb="xs">
        {t("searchPage.notSearched")}
      </Text>
      <SortGroupTable
        testPrefix="search-skipped"
        testId="search-skipped"
        rows={rows}
        columns={[
          { key: "column", label: t("searchPage.columnColumn"), sortValue: (s) => s.place },
          { key: "reason", label: t("searchPage.columnReason"), sortValue: (s) => s.reason },
        ]}
        headers={[{ col: "column" }, { col: "reason" }]}
        colSpan={2}
        rowKey={(s) => s.place}
        render={(s) => (
          <ListRow key={s.place} testId="search-skipped-row">
            <Table.Td>{s.place}</Table.Td>
            <Table.Td>{s.reason}</Table.Td>
          </ListRow>
        )}
      />
    </>
  );
}
