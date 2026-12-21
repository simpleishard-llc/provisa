// Copyright (c) 2026 Kenneth Stott
// Canary: 9a4f2c71-5d8e-4b36-b1a9-e2c7d0f6385b
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2259: the Glossary page -- the approved terms read like a book's glossary: each headword,
// its other names, its plain-prose definition and its related terms as links within the page; a
// name defined differently per domain is one entry with numbered senses labelled by domain.
// REQ-2277: the standard header (title, filter) and the order as tabs, A–Z or recently changed; the
// filter and the tab are in the URL. REQ-2259 (amended 2026-12-04): no domain filter of its own --
// the navbar Domains filter narrows the book to the terms of the selected domains, and clearing it
// shows every term the role reads.

import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import {
  Alert,
  Anchor,
  Badge,
  Group,
  Loader,
  Stack,
  Tabs,
  Text,
  Title,
  UnstyledButton,
} from "@mantine/core";
import { BookA } from "lucide-react";
import { ENTERPRISE_DOMAIN, fetchGlossaryEntries } from "../../api/glossary";
import { PageTitle } from "../../components/PageTitle";
import { FilterInput } from "../../components/admin/FilterInput";
import { useUrlFilter, useUrlTab } from "../../components/list/useUrlFilter";
import { EntityLink } from "../../components/EntityLink";
import {
  buildEntries,
  filterEntries,
  LETTERS,
  letterAnchor,
  senseAnchor,
  sortEntries,
  type GlossaryEntry,
  type GlossarySense,
  type GlossarySort,
  type TermRef,
} from "./glossaryBook";
import { ListPager } from "../../components/list/ListTable";
import { LIST_PAGE_SIZE, useListPage } from "../../components/list/useListSortGroup";
import { useDomainFilter } from "../../context/DomainFilterContext";
import { useViewDomains } from "../../lib/viewDomains";

const SORTS: readonly GlossarySort[] = ["name", "recent"];

/** The page of the book the entry at `index` is on. */
const pageOf = (index: number) => Math.floor(index / LIST_PAGE_SIZE);

function scrollTo(id: string) {
  document.getElementById(id)?.scrollIntoView({ behavior: "smooth", block: "start" });
}

export function GlossaryPage() {
  const { t } = useTranslation();
  const [entries, setEntries] = useState<GlossaryEntry[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [search, setSearch] = useUrlFilter();
  const within = useViewDomains();
  const { ensureDomainChecked } = useDomainFilter();
  const [sort, setSort] = useUrlTab<GlossarySort>("sort", SORTS);
  // A place to scroll to once it is drawn: a related term the filters hid (they are cleared), or an
  // entry on another page of the book (that page is turned to).
  const pending = useRef<{ find: (e: GlossaryEntry) => boolean; anchor: string } | null>(null);

  useEffect(() => {
    fetchGlossaryEntries().then(
      (data) => setEntries(buildEntries(data)),
      (e: Error) => setError(e.message),
    );
  }, []);

  const shown = useMemo(
    () =>
      entries === null
        ? []
        : sortEntries(filterEntries(entries, search, within === null ? [] : [...within]), sort),
    [entries, search, within, sort],
  );
  const lettersShown = useMemo(() => new Set(shown.map((e) => e.letter)), [shown]);
  // REQ-2367: the book draws one page of its entries; the letters and the count cover them all.
  const page = useListPage(shown, "glossary");
  const { page: pageShown, setPage } = page.state;

  useEffect(() => {
    const target = pending.current;
    if (target === null) return;
    const index = shown.findIndex(target.find);
    if (index >= 0 && pageOf(index) !== pageShown) {
      setPage(pageOf(index));
      return;
    }
    if (index >= 0) scrollTo(target.anchor);
    pending.current = null;
  }, [shown, pageShown, setPage]);

  /** Scrolls to the entry `find` picks, turning to its page first. False when none is shown. */
  const reveal = (find: (e: GlossaryEntry) => boolean, anchor: string): boolean => {
    const index = shown.findIndex(find);
    if (index < 0) return false;
    if (pageOf(index) === pageShown) {
      scrollTo(anchor);
    } else {
      pending.current = { find, anchor };
      setPage(pageOf(index));
    }
    return true;
  };

  const goToTerm = (id: number) => {
    const find = (e: GlossaryEntry) => e.senses.some((s) => s.id === id);
    if (reveal(find, senseAnchor(id))) return;
    pending.current = { find, anchor: senseAnchor(id) };
    setSearch("");
    // A related term the navbar's narrowing hides is brought in by adding its domains to the view;
    // a term the book does not hold (not approved, or not read) has none to add.
    if (entries === null) throw new Error("a term link is drawn only from the loaded book");
    const sense = entries.flatMap((e) => e.senses).find((s) => s.id === id);
    if (sense === undefined) return;
    for (const d of sense.domains) if (d !== ENTERPRISE_DOMAIN) ensureDomainChecked(d);
  };

  const header = (
    <div className="page-header">
      <PageTitle icon={BookA}>{t("glossaryPage.title")}</PageTitle>
      <FilterInput
        value={search}
        onChange={setSearch}
        placeholder={t("glossaryPage.searchPlaceholder")}
        testId="glossary-search"
        remember={false}
      />
    </div>
  );

  if (error !== null) {
    return (
      <div className="page page-sticky-head">
        {header}
        <Alert color="red" data-testid="glossary-error">
          {t("glossaryPage.loadFailed", { message: error })}
        </Alert>
      </div>
    );
  }
  if (entries === null) {
    return (
      <div className="page page-sticky-head">
        {header}
        <Loader size="sm" />
      </div>
    );
  }

  // The page's entries under their letters: a letter whose entries run across pages heads each.
  const onPage = new Set(page.rows.map((e) => e.letter));
  const sections: { letter: string | null; entries: GlossaryEntry[] }[] =
    sort === "name"
      ? LETTERS.filter((l) => onPage.has(l)).map((l) => ({
          letter: l,
          entries: page.rows.filter((e) => e.letter === l),
        }))
      : [{ letter: null, entries: page.rows }];

  // Maintainer 2026-12-21: the list pages' layout (App.css .page-sticky-head). The head, sort, letter
  // bar and count hold their place, the pager stays beneath, and only the term list scrolls, in the
  // page's one scrollport (.table-scroll), so a letter jumped to never takes the head off screen.
  return (
    <div className="page page-sticky-head" data-testid="glossary-page">
      {header}
      <Stack gap="md" maw={880} mb="md">
        <Text c="dimmed" size="sm">
          {t("glossaryPage.intro")}
        </Text>
        <Tabs value={sort} onChange={(v) => v && setSort(v as GlossarySort)}>
          <Tabs.List aria-label={t("glossaryPage.sort")} data-testid="glossary-sort">
            {SORTS.map((v) => (
              <Tabs.Tab key={v} value={v} data-testid={`glossary-sort-${v}`}>
                {t(v === "name" ? "glossaryPage.sortName" : "glossaryPage.sortRecent")}
              </Tabs.Tab>
            ))}
          </Tabs.List>
        </Tabs>
        {sort === "name" && (
          <Group
            gap={4}
            role="navigation"
            aria-label={t("glossaryPage.letterBar")}
            data-testid="glossary-letters"
          >
            {LETTERS.map((l) => (
              <UnstyledButton
                key={l}
                disabled={!lettersShown.has(l)}
                onClick={() => reveal((e) => e.letter === l, letterAnchor(l))}
                aria-label={l === "#" ? t("glossaryPage.otherLetter") : l}
                data-testid={`glossary-letter-${l}`}
                px={6}
                fw={600}
                c={lettersShown.has(l) ? "blue" : "dimmed"}
                style={{ cursor: lettersShown.has(l) ? "pointer" : "default" }}
              >
                {l === "#" ? t("glossaryPage.otherLetter") : l}
              </UnstyledButton>
            ))}
          </Group>
        )}
        <Text size="sm" c="dimmed" data-testid="glossary-count">
          {t("glossaryPage.count", { count: shown.length })}
        </Text>
        {shown.length === 0 && (
          <Text data-testid="glossary-empty">
            {entries.length === 0 ? t("glossaryPage.empty") : t("glossaryPage.noMatch")}
          </Text>
        )}
      </Stack>
      <div className="table-scroll" data-testid="glossary-scroll">
        <Stack gap="md" maw={880}>
          {sections.map((section) => (
            <Stack key={section.letter ?? "recent"} gap="sm">
              {section.letter !== null && (
                <Title
                  order={3}
                  id={letterAnchor(section.letter)}
                  data-testid={`glossary-section-${section.letter}`}
                  style={{ borderBottom: "1px solid var(--mantine-color-default-border)" }}
                >
                  {section.letter === "#" ? t("glossaryPage.otherLetter") : section.letter}
                </Title>
              )}
              {section.entries.map((entry) => (
                <EntryView key={entry.key} entry={entry} onTerm={goToTerm} />
              ))}
            </Stack>
          ))}
        </Stack>
      </div>
      <ListPager state={page.state} />
    </div>
  );
}

function EntryView({ entry, onTerm }: { entry: GlossaryEntry; onTerm: (id: number) => void }) {
  const numbered = entry.senses.length > 1;
  return (
    <div data-testid={`glossary-entry-${entry.key}`}>
      <div>
        {numbered ? (
          <Text span fw={700} size="lg">
            {entry.name}
          </Text>
        ) : (
          <EntityLink
            kind="term"
            id={entry.senses[0].id}
            testId={`glossary-name-${entry.senses[0].id}`}
          >
            <Text span fw={700} size="lg" c="inherit">
              {entry.name}
            </Text>
          </EntityLink>
        )}
      </div>
      <Stack gap={6} mt={2}>
        {entry.senses.map((sense, i) => (
          <SenseView
            key={sense.id}
            sense={sense}
            number={numbered ? i + 1 : null}
            name={entry.name}
            onTerm={onTerm}
          />
        ))}
      </Stack>
    </div>
  );
}

function SenseView({
  sense,
  number,
  name,
  onTerm,
}: {
  sense: GlossarySense;
  number: number | null;
  name: string;
  onTerm: (id: number) => void;
}) {
  const { t } = useTranslation();
  const domainLabel = sense.domains
    .map((d) => (d === ENTERPRISE_DOMAIN ? t("glossaryPage.allDomains") : d))
    .join(", ");
  return (
    <div
      id={senseAnchor(sense.id)}
      data-testid={`glossary-sense-${sense.id}`}
      style={{ scrollMarginTop: 80 }}
    >
      {number !== null && (
        <Group gap={6} wrap="nowrap" align="baseline">
          <Text fw={600} data-testid={`glossary-sense-number-${sense.id}`}>
            {number}.
          </Text>
          {domainLabel !== "" && (
            <Badge
              variant="light"
              size="sm"
              tt="none"
              data-testid={`glossary-sense-domain-${sense.id}`}
            >
              <EntityLink kind="term" id={sense.id} testId={`glossary-name-${sense.id}`}>
                {domainLabel}
              </EntityLink>
            </Badge>
          )}
          {domainLabel === "" && (
            <EntityLink kind="term" id={sense.id} testId={`glossary-name-${sense.id}`}>
              {name}
            </EntityLink>
          )}
        </Group>
      )}
      {sense.alsoCalled.length > 0 && (
        <Related
          label={t("glossaryPage.alsoCalled")}
          terms={sense.alsoCalled}
          onTerm={onTerm}
          kind="also"
          id={sense.id}
        />
      )}
      {sense.definition && (
        <Text size="sm" mt={2} data-testid={`glossary-definition-${sense.id}`}>
          {sense.definition}
        </Text>
      )}
      {sense.kindOf.length > 0 && (
        <Related
          label={t("glossaryPage.kindOf")}
          terms={sense.kindOf}
          onTerm={onTerm}
          kind="kindof"
          id={sense.id}
        />
      )}
      {sense.kinds.length > 0 && (
        <Related
          label={t("glossaryPage.kinds")}
          terms={sense.kinds}
          onTerm={onTerm}
          kind="kinds"
          id={sense.id}
        />
      )}
      {sense.seeAlso.length > 0 && (
        <Related
          label={t("glossaryPage.seeAlso")}
          terms={sense.seeAlso}
          onTerm={onTerm}
          kind="seealso"
          id={sense.id}
        />
      )}
    </div>
  );
}

function Related({
  label,
  terms,
  onTerm,
  kind,
  id,
}: {
  label: string;
  terms: TermRef[];
  onTerm: (id: number) => void;
  kind: string;
  id: number;
}) {
  const links: ReactNode[] = [];
  terms.forEach((r, i) => {
    if (i > 0) links.push(", ");
    links.push(
      <Anchor
        key={r.id}
        href={`#${senseAnchor(r.id)}`}
        onClick={(e) => {
          e.preventDefault();
          onTerm(r.id);
        }}
        data-testid={`glossary-related-${r.id}`}
      >
        {r.name}
      </Anchor>,
    );
  });
  return (
    <Text size="sm" mt={2} data-testid={`glossary-${kind}-${id}`}>
      <Text span fs="italic" c="dimmed">
        {label}:
      </Text>{" "}
      {links}
    </Text>
  );
}
