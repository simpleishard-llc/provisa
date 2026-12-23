// Copyright (c) 2026 Kenneth Stott
// Canary: f0918c45-75bc-411c-bdc0-0a04b4b20195
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2282 (A SEARCH PAGE): Context > Search. One question asked of every natural_language column
// the reader may read, through the command provisa.search_text: the page makes the same call as the
// SQL it shows, so its results are the command's own rows. Each source's results are shown as it
// finishes (SEARCH STREAMS BY DATABASE), and the search can be cancelled. The question and the
// tables are in the page's address. The domains searched are those ticked in the navbar's Domains
// picker; a link naming domains ticks them there.

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { Alert, Button, Code, Group, Text, TextInput } from "@mantine/core";
import {
  fetchSearchScope,
  readHitRow,
  readHitSection,
  searchTextSql,
  type SearchColumn,
  type SearchHit,
  type SearchScope,
} from "../../api/searchText";
import { CopyButton } from "../../components/CopyButton";
import { EntityPageLink } from "../../components/EntityLink";
import { MultiSelect } from "../../components/MultiSelect";
import { DetailFields } from "../../components/detail/DetailFields";
import { PanelBody } from "../../components/list/PanelBody";
import { SplitPane } from "../../components/list/SplitPane";
import { namedIn, useRememberedDetail } from "../../components/list/useDetailParam";
import { useAuth } from "../../context/AuthContext";
import { useDomainFilter } from "../../context/DomainFilterContext";
import { useTechnicalScope } from "../../hooks/useTagQueries";
import { entityLink, sectionMark } from "../../lib/entityHref";
import { useViewDomains } from "../../lib/viewDomains";
import { isInternalDomain } from "../../lib/internalDomains";
import { domainToSqlName } from "../../naming";
import { SearchProgress, SearchResults, SkippedColumns } from "./SearchResults";
import { useStreamedSearch } from "./useStreamedSearch";

const message = (e: unknown) => (e instanceof Error ? e.message : String(e));

/** The names a parameter lists. SQL names hold no comma. */
const listed = (value: string | null) => (value ? value.split(",").filter(Boolean) : []);

/** A read's outcome, kept with what it read: shown only while that is still what is asked. */
interface Outcome<T> {
  of: string;
  value?: T;
  error?: string;
}

/** `read`'s outcome for `of` (none while `of` is null), read again whenever `of` changes. */
function useRead<T>(of: string | null, read: () => Promise<T>): Outcome<T> | null {
  const [outcome, setOutcome] = useState<Outcome<T> | null>(null);
  useEffect(() => {
    if (of === null) return;
    let current = true;
    read()
      .then((value) => current && setOutcome({ of, value }))
      .catch((e) => current && setOutcome({ of, error: message(e) }));
    return () => {
      current = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `of` names all that `read` reads
  }, [of]);
  return outcome !== null && outcome.of === of ? outcome : null;
}

/** The domains a search is run over, by SQL name: those ticked in the navbar's Domains picker,
 *  every domain where it narrows nothing. The picker offers no technical domain on a Context page
 *  (REQ-2141), so one left ticked on another page is not searched. `tables` are the tables the
 *  search names. */
function useSearchDomains(tables: string[]) {
  const within = useViewDomains();
  const { domains: all, ensureDomainChecked } = useDomainFilter();
  const { technicalScope, loaded, error } = useTechnicalScope(within !== null);
  // REQ-2277 (amended 2026-12-16): nor any system domain, so none is offered to bring into view.
  const offered = (id: string) => !technicalScope.domains.includes(id) && !isInternalDomain(id);
  const inView =
    within === null ? null : [...within].filter(offered).map(domainToSqlName).filter(Boolean);
  const shows = (name: string) => inView === null || inView.includes(name);
  const tableDomains = tables.map((name) => name.split(".")[0]);
  // The reader's own domains a named table is in and the navbar leaves out.
  const hidden = all.filter((id) => {
    const name = domainToSqlName(id);
    return offered(id) && tableDomains.includes(name) && !shows(name);
  });
  return {
    names: inView ?? [],
    narrowed: inView !== null,
    /** Which domains the picker offers is still being read, or could not be (`error`). */
    unread: within !== null && !loaded,
    error,
    /** None the picker offers is ticked: an empty list would search them all. */
    none: inView !== null && inView.length === 0,
    shows,
    hidden,
    showHidden: () => hidden.forEach(ensureDomainChecked),
  };
}

export function SearchPage() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { actingRoles, capabilities } = useAuth();
  const { domains: allDomains, domainsPending, ensureDomainChecked } = useDomainFilter();
  const [params] = useSearchParams();
  const question = params.get("q") ?? "";
  // The domains a link names, until they are ticked in the navbar's picker.
  const linked = params.get("domains");
  const tables = listed(params.get("tables"));
  const view = useSearchDomains(tables);
  const settling = domainsPending || linked !== null || view.unread;

  const scope = useRead<SearchScope>(actingRoles, () => fetchSearchScope(actingRoles!));
  const columns = scope?.value?.columns ?? [];
  const columnOf = (p: { domain: string; table: string; column: string }) =>
    columns.find((c) => c.domain === p.domain && c.table === p.table && c.column === p.column);

  const sql =
    question === "" || view.none || settling ? null : searchTextSql(question, view.names, tables);
  // Asking the same question again reads it again.
  const [asked, setAsked] = useState(0);
  const role = actingRoles;
  const found = useStreamedSearch(
    sql === null || role === null ? null : JSON.stringify([sql, role, asked]),
    sql === null ? null : { question, domains: view.names, tables },
    role,
  );

  const { search } = useLocation();
  const named = namedIn("search", search);
  const shownIds = found === null ? [] : found.hits.map((h) => h.id);
  const detail = useRememberedDetail("search", {
    // No question, no results; null while they are read, and while the result the address names
    // may still come from a source not yet answered, or has arrived and is not added yet.
    shown:
      settling ||
      (sql !== null && found === null) ||
      ((found?.state === "searching" || found?.adding) &&
        (named === null || !shownIds.includes(named)))
        ? null
        : shownIds,
    // The page holds no result it does not list.
    leftOut: () => null,
  });
  const open = found?.hits.find((h) => h.id === detail.id);

  const { setParam } = detail;
  useEffect(() => {
    // The picker's domains are the acting role's: none to tick before it is known.
    if (linked === null || domainsPending || role === null) return;
    const names = listed(linked);
    for (const id of allDomains) if (names.includes(domainToSqlName(id))) ensureDomainChecked(id);
    setParam("domains", null, { replace: true });
  }, [linked, domainsPending, role, allDomains, ensureDomainChecked, setParam]);

  const [draft, setDraft] = useState(question);
  // A link naming another question, and Back, decide the box.
  const [seeded, setSeeded] = useState(question);
  if (question !== seeded) {
    setSeeded(question);
    setDraft(question);
  }
  const ask = () => {
    const next = draft.trim();
    if (next === question) setAsked((n) => n + 1);
    else detail.setParam("q", next === "" ? null : next);
  };
  const chooseTables = (names: string[]) =>
    detail.setParam("tables", names.length === 0 ? null : names.join(","));

  const [problem, setProblem] = useState<string | null>(null);
  const openHit = async (hit: SearchHit) => {
    setProblem(null);
    if (detail.id === hit.id) {
      detail.close();
      return;
    }
    const column = columnOf(hit);
    if (column?.section && role !== null) {
      // A document's result opens its section, read as the reader to name it.
      try {
        const section = await readHitSection(column, column.section, hit.rowKey, role);
        if (section !== null) {
          const mark = sectionMark(section.heading, section.page);
          const to = entityLink(capabilities, "section", section.document, undefined, mark);
          if (to !== undefined) {
            navigate(to);
            return;
          }
        }
      } catch (e) {
        setProblem(message(e));
        return;
      }
    }
    detail.open(hit.id);
  };

  const option = (name: string) => ({ id: name, label: name });
  const inView = columns.filter((c) => view.shows(c.domain));
  const tableOptions = [
    ...new Set([...inView.map((c) => `${c.domain}.${c.table}`), ...tables]),
  ].sort();

  return (
    <div
      className="page page-sticky-head"
      data-testid="search-page"
      onScrollCapture={found?.onActivity}
      onWheelCapture={found?.onActivity}
      onPointerDownCapture={found?.onActivity}
      onPointerMoveCapture={found?.onActivity}
      onKeyDownCapture={found?.onActivity}
    >
      <form
        onSubmit={(e) => {
          e.preventDefault();
          ask();
        }}
        data-testid="search-form"
      >
        <Group align="flex-end" gap="sm" mb="sm">
          <TextInput
            style={{ flex: "2 1 24rem" }}
            type="search"
            label={t("searchPage.question")}
            placeholder={t("searchPage.questionPlaceholder")}
            value={draft}
            onChange={(e) => setDraft(e.currentTarget.value)}
            data-testid="search-question"
          />
          <MultiSelect
            style={{ flex: "1 1 12rem" }}
            label={t("searchPage.tables")}
            placeholder={tables.length === 0 ? t("searchPage.all") : undefined}
            options={tableOptions.map(option)}
            value={tables}
            onChange={chooseTables}
          />
          <Button type="submit" data-testid="search-submit">
            {t("searchPage.search")}
          </Button>
        </Group>
      </form>
      {scope?.error !== undefined && <Alert color="red">{scope.error}</Alert>}
      {view.unread && view.error !== undefined && (
        <Alert color="red" mb="sm" data-testid="search-domains-unread">
          {view.error.message}
        </Alert>
      )}
      {/* REQ-2282 (amended 2026-12-17): nothing to search only when the reader reads neither a
          tagged column nor a library document. */}
      {scope?.value !== undefined && !scope.value.tagged && !scope.value.documents && (
        <Alert color="blue" mb="sm" data-testid="search-nothing-tagged">
          {t("searchPage.nothingTagged")}{" "}
          <EntityPageLink href="/tables" inherit testId="search-open-tables">
            {t("searchPage.openTables")}
          </EntityPageLink>
        </Alert>
      )}
      {(scope?.value?.tagged === true || scope?.value?.documents === true) &&
        view.narrowed &&
        !settling &&
        inView.length === 0 && (
          <Alert color="blue" mb="sm" data-testid="search-nothing-in-domains">
            {t("searchPage.nothingInDomains")}
          </Alert>
        )}
      {scope?.value?.vectorModel === false && (
        <Alert color="blue" mb="sm" data-testid="search-no-model">
          {t("searchPage.noVectorModel")}{" "}
          <EntityPageLink href="/admin/ai-models" inherit testId="search-open-models">
            {t("searchPage.openAiModels")}
          </EntityPageLink>
        </Alert>
      )}
      {view.hidden.length > 0 && (
        <Alert color="yellow" mb="sm" data-testid="search-out-of-view">
          <Group gap="sm">
            {t("searchPage.outOfView", { domains: view.hidden.join(", ") })}
            <Button size="xs" variant="light" onClick={view.showHidden} data-testid="search-show">
              {t("searchPage.showDomains")}
            </Button>
          </Group>
        </Alert>
      )}
      {found?.error !== undefined && (
        <Alert color="red" mb="sm" data-testid="search-error">
          {typeof found.error === "string" ? found.error : t("searchPage.ended")}
        </Alert>
      )}
      {problem !== null && (
        <Alert color="red" mb="sm" data-testid="search-problem">
          {problem}
        </Alert>
      )}
      {sql !== null && (
        <Group gap="xs" wrap="nowrap" mb="sm" data-testid="search-sql">
          <Text size="xs" c="dimmed" style={{ flex: "0 0 auto" }}>
            {t("searchPage.sql")}
          </Text>
          <Code style={{ minWidth: 0, overflowWrap: "anywhere" }}>{sql}</Code>
          <CopyButton text={sql} size={14} hint={t("searchPage.copySql")} />
        </Group>
      )}
      <SplitPane
        outOfList={detail.outOfList}
        testId="search-split"
        storageKey="provisa.search.detailWidth"
        title={open === undefined ? "" : `${open.domain} · ${open.table}`}
        onClose={() => detail.close()}
        labels={{
          panel: t("searchPage.panelLabel"),
          resize: t("tablesPage.resizeDetail"),
          expand: t("tablesPage.expandDetail"),
          restore: t("tablesPage.restoreDetail"),
          close: t("tablesPage.closeDetail"),
          backToList: t("tablesPage.backToList"),
        }}
        list={
          <>
            {question === "" && (
              <Text c="dimmed" data-testid="search-prompt">
                {t("searchPage.prompt")}
              </Text>
            )}
            {found !== null && <SearchProgress search={found} />}
            {/* "Nothing matches" only from a search every database answered. */}
            {found !== null && (found.state === "done" || found.hits.length > 0) && (
              <SearchResults
                hits={found.hits}
                question={question}
                corrected={found.corrected}
                columnOf={columnOf}
                openId={detail.id}
                onOpen={(hit) => void openHit(hit)}
              />
            )}
            {found !== null && found.notSearched.length + found.unfinished.length > 0 && (
              <SkippedColumns skipped={found.notSearched} unfinished={found.unfinished} />
            )}
          </>
        }
      >
        {open !== undefined && role !== null && scope?.value !== undefined ? (
          <PanelBody>
            <HitRow hit={open} column={columnOf(open)} role={role} />
          </PanelBody>
        ) : null}
      </SplitPane>
    </div>
  );
}

const valueText = (v: unknown): string | null => {
  if (v === null) return null;
  return typeof v === "object" ? JSON.stringify(v) : String(v);
};

/** A result's row, read as the reader. */
function HitRow({
  hit,
  column,
  role,
}: {
  hit: SearchHit;
  column: SearchColumn | undefined;
  role: string;
}) {
  const { t } = useTranslation();
  const row = useRead(column === undefined ? null : JSON.stringify([hit.id, role]), () =>
    readHitRow(column!, hit.rowKey, role),
  );
  // Its column is searched no more, or its row reads as none.
  if (column === undefined || row?.value === null) {
    return <Text data-testid="search-row-gone">{t("searchPage.rowGone")}</Text>;
  }
  if (row?.error !== undefined) return <Alert color="red">{row.error}</Alert>;
  if (row?.value === undefined) return <Text c="dimmed">{t("searchPage.rowLoading")}</Text>;
  return (
    <DetailFields
      testId="search-row"
      fields={Object.entries(row.value).map(([name, value]) => ({
        label: name,
        value: valueText(value),
      }))}
    />
  );
}
