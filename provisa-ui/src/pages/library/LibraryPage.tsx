// Copyright (c) 2026 Kenneth Stott
// Canary: 6d2a8f41-9e7b-4c35-a1d0-8b5e3f7c2a96
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2185: the Library, a top-level page shaped like every other: the documents the caller may
// read in a list (title, source, index status, readers, added or refreshed) under the shared
// filter, with the selected one in the panel on the right. The library-editing right adds,
// refreshes and removes on the same page, and sets how the library is searched. A document added
// here exists at once and is indexed in the background, so the list reads itself again while any
// document is indexing.
// REQ-2259 (amended 2026-12-04): no domain filter of its own -- the navbar Domains filter narrows
// the list to the documents related to a selected domain (its document domains, REQ-2282), a
// whole-org (*) document under every domain; clearing it shows every document the role reads.
// REQ-2389: above the list, the folders and repositories it reads, each file a document of the list;
// one is opened in the panel by ?collection=<id>, and the page reads both again while one scans.
// REQ-2185 (amended 2026-12-18): Write document opens the Markdown editor (LibraryWriteForm); a
// written document's panel opens it again to edit it. (Amended 2026-12-19.) The editor is in the
// panel: a new document is written in the add panel, which stays on it once saved and opens its
// own panel when it is closed; leaving it with changes not saved asks first.

import React, { useCallback, useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Alert, Button, Checkbox, Group, Table, Text } from "@mantine/core";
import { useSearchParams } from "react-router-dom";
import { TriangleAlert } from "lucide-react";
import {
  fetchCollections,
  fetchLibrary,
  fetchReviewsDue,
  type CollectionDefaults,
  type LibraryCollection,
  type LibraryDocument,
} from "../../api/referenceLibrary";
import { tablesChanged } from "../../apolloClient";
import { FilterInput } from "../../components/admin/FilterInput";
import {
  ListEmpty,
  ListHead,
  ListItems,
  ListPager,
  ListRow,
  ListTable,
} from "../../components/list/ListTable";
import { SplitPane } from "../../components/list/SplitPane";
import { usePanelLeave } from "../../components/list/panelLeave";
import { useRememberedDetail } from "../../components/list/useDetailParam";
import {
  detailListOf,
  domainNarrowing,
  filterNarrowing,
  searchNarrowing,
  shownBy,
} from "../../components/list/leftOut";
import { WHOLE_ORG } from "../../components/admin/referenceScope";
import { useDomainFilter } from "../../context/DomainFilterContext";
import { useViewDomains } from "../../lib/viewDomains";
import { useUrlFilter } from "../../components/list/useUrlFilter";
import { useListSortGroup, type ListColumn } from "../../components/list/useListSortGroup";
import { CountStrip } from "../../components/list/CountStrip";
import { FilterLine } from "../../components/list/FilterLine";
import { statusNarrowing, useStatusFilter } from "../../components/list/statusFilter";
import { PageLoading } from "../../components/PageLoading";
import { useCapability } from "../../hooks/useCapability";
import { documentMark } from "../../lib/documentMark";
import { DocumentStatusBadge, IndexBadge, ReaderBadges } from "./LibraryBadges";
import { LibraryAddForm } from "./LibraryAddForm";
import { LibraryCollectionList, LibraryCollectionPanel } from "./LibraryCollections";
import { LibraryDetail } from "./LibraryDetail";
import { LibraryWriteForm } from "./LibraryWriteForm";
import {
  addedOrRefreshed,
  COLLECTION_PARAM,
  libraryRowTexts,
  REVIEWS_DUE_PARAM,
  when,
} from "./libraryParts";
import { PageActions } from "../../components/PageActions";
import { PageCommand } from "../../components/PageCommand";
import { CreateButton } from "../../components/CreateButton";

/** How often the list is read again while a document is indexing, in milliseconds. */
const POLL_MS = 3000;

const documentStatusOf = (d: LibraryDocument) => d.status;

export function LibraryPage() {
  const { t, i18n } = useTranslation();
  const canEdit = useCapability("glossary_rw");
  const [documents, setDocuments] = useState<LibraryDocument[] | null>(null);
  const [collections, setCollections] = useState<LibraryCollection[]>([]);
  const [defaults, setDefaults] = useState<CollectionDefaults | null>(null);
  const [error, setError] = useState("");
  // REQ-2277: the list's filter, in the URL.
  const [search, setSearch] = useUrlFilter();
  const [searchParams, setSearchParams] = useSearchParams();
  const reviewsDueOnly = searchParams.get(REVIEWS_DUE_PARAM) === "1";
  // REQ-2389: `?collection=<id>` is the open folder's or repository's panel.
  const collectionParam = searchParams.get(COLLECTION_PARAM);
  const openCollection = collectionParam === null ? null : Number(collectionParam);
  // The documents with reviews due, read while the list is narrowed to them.
  const [due, setDue] = useState<ReadonlySet<number> | null>(null);
  const setReviewsDueOnly = (on: boolean) =>
    setSearchParams(
      (p) => {
        const n = new URLSearchParams(p);
        if (on) n.set(REVIEWS_DUE_PARAM, "1");
        else n.delete(REVIEWS_DUE_PARAM);
        return n;
      },
      { replace: true },
    );
  // REQ-2241: `?document=<id>` is the open document's panel.
  // REQ-2260: and the one left open is open again on coming back.
  // REQ-2277 rule 9: a document is open only while the list -- the reviews-due narrowing, and the
  // search (REQ-2143: the web-search syntax, over every text a row shows) -- shows its row. While
  // the documents with reviews due are read, the narrowed list is still loading.
  const within = useViewDomains();
  const { ensureDomainChecked } = useDomainFilter();
  const listNarrowings = [
    // A whole-org document is related to every domain: no narrowing hides it.
    domainNarrowing<LibraryDocument>(t, within, ensureDomainChecked, (d) =>
      d.domains.includes(WHOLE_ORG) ? [] : d.domains,
    ),
    filterNarrowing<LibraryDocument>(
      t,
      reviewsDueOnly,
      t("referenceLibrary.reviewsDueOnly"),
      (d) => due !== null && due.has(d.id),
      () => setReviewsDueOnly(false),
    ),
    searchNarrowing<LibraryDocument>(
      t,
      search,
      () => setSearch(""),
      (d) => libraryRowTexts(d, t, i18n.language),
    ),
  ];
  // REQ-2277 (amended 2026-12-20): the count strip's status chip narrows the list, named in the URL.
  const [documentStatus, setDocumentStatus] = useStatusFilter();
  const statusNarrowed = statusNarrowing<LibraryDocument>(t, documentStatus, documentStatusOf, () =>
    setDocumentStatus(""),
  );
  const listLoading = documents === null || (reviewsDueOnly && due === null);
  const detail = useRememberedDetail(
    "library",
    detailListOf(
      t,
      listLoading ? null : documents,
      (d) => String(d.id),
      (d) => d.title,
      [...listNarrowings, statusNarrowed],
    ),
  );
  const selected = detail.id === null ? null : Number(detail.id);
  // Written through the detail's own address writes, which batch: a close that also clears the
  // collection (the panel's close) keeps both changes rather than the last one alone.
  const setOpenCollection = (id: number | null) =>
    detail.setParam(COLLECTION_PARAM, id === null ? null : String(id), { replace: true });
  const setSelected = (id: number | null) =>
    id === null ? detail.close() : detail.open(String(id));
  const [adding, setAdding] = useState(false);
  // A new document being written in the panel, blank or copied from a written one, and once saved
  // the document it is; null, none is.
  const [writing, setWriting] = useState<{
    copyOf: LibraryDocument | null;
    saved: LibraryDocument | null;
  } | null>(null);
  // The panel's leave question, for this page's own openers of another form or item.
  const leave = usePanelLeave();

  const readCollections = useCallback(
    () =>
      fetchCollections()
        .then((r) => {
          setCollections(r.collections);
          setDefaults(r.defaults);
        })
        .catch((e) => setError(e instanceof Error ? e.message : String(e))),
    [],
  );

  useEffect(() => {
    fetchLibrary()
      .then(setDocuments)
      .catch((e) => setError(e instanceof Error ? e.message : String(e)));
    void readCollections();
  }, [readCollections]);

  useEffect(() => {
    if (!reviewsDueOnly) return;
    let live = true;
    fetchReviewsDue(null).then(
      (r) => live && setDue(new Set(r.documents.map((d) => d.id))),
      (e: unknown) => live && setError(e instanceof Error ? e.message : String(e)),
    );
    return () => {
      live = false;
    };
  }, [reviewsDueOnly]);

  const indexing =
    (documents ?? []).some((d) => d.index_status === "indexing") ||
    collections.some((c) => c.scan_status === "scanning");
  useEffect(() => {
    if (!indexing) return;
    const timer = window.setInterval(() => {
      fetchLibrary()
        .then(setDocuments)
        .catch((e) => setError(e instanceof Error ? e.message : String(e)));
      void readCollections();
    }, POLL_MS);
    return () => {
      window.clearInterval(timer);
      // REQ-2252: the server read them behind the write it had answered, and their domains'
      // tables take their rows then: the tables and their links are read again once it is done.
      tablesChanged();
    };
  }, [indexing, readCollections]);

  // The documents the count strip counts: every narrowing but its own status chip.
  const counted = shownBy(documents ?? [], listNarrowings);
  const filtered = shownBy(counted, [statusNarrowed]);

  const columns: ListColumn<LibraryDocument>[] = useMemo(
    () => [
      { key: "title", label: t("referenceLibrary.colTitle"), sortValue: (d) => d.title },
      { key: "source", label: t("referenceLibrary.colSource"), sortValue: (d) => d.source },
      {
        key: "index",
        label: t("referenceLibrary.colIndex"),
        sortValue: (d) => d.index_status,
        groupValue: (d) =>
          d.index_status === "ready"
            ? t("referenceLibrary.indexReady")
            : d.index_status === "failed"
              ? t("referenceLibrary.indexFailed")
              : t("referenceLibrary.indexIndexing"),
      },
      {
        key: "readers",
        label: t("referenceLibrary.colReaders"),
        sortValue: (d) => d.domains.join(","),
      },
      {
        key: "changed",
        label: t("referenceLibrary.colAddedOrRefreshed"),
        sortValue: (d) => addedOrRefreshed(d),
      },
    ],
    [t],
  );
  const sortGroup = useListSortGroup(filtered, columns, "library");

  if (listLoading && !error) {
    return <PageLoading message={t("referenceLibrary.loading")} />;
  }

  const doc = selected === null ? null : ((documents ?? []).find((d) => d.id === selected) ?? null);
  const replace = (d: LibraryDocument) =>
    setDocuments((prev) => (prev ?? []).map((x) => (x.id === d.id ? d : x)));

  const collection =
    openCollection === null ? null : (collections.find((c) => c.id === openCollection) ?? null);
  const replaceCollection = (c: LibraryCollection) =>
    setCollections((prev) => prev.map((x) => (x.id === c.id ? c : x)));

  const written = (d: LibraryDocument) => {
    setDocuments((prev) =>
      (prev ?? []).some((x) => x.id === d.id)
        ? (prev ?? []).map((x) => (x.id === d.id ? d : x))
        : [d, ...(prev ?? [])],
    );
    setWriting((w) => (w === null ? w : { ...w, saved: d }));
  };
  // Leaving the new document's form: once saved, its own panel opens in its place.
  const closeWriting = () => {
    const saved = writing?.saved ?? null;
    setWriting(null);
    if (saved !== null) setSelected(saved.id);
  };

  const panel = writing ? (
    <LibraryWriteForm
      key={writing.copyOf === null ? "new" : `copy-${writing.copyOf.id}`}
      doc={null}
      copyOf={writing.copyOf}
      onSaved={written}
      onClose={closeWriting}
    />
  ) : adding ? (
    <LibraryAddForm
      defaults={defaults}
      onCancel={() => setAdding(false)}
      onAdded={(d) => {
        setDocuments((prev) => [d, ...(prev ?? [])]);
        setAdding(false);
        setSelected(d.id);
      }}
      onAddedCollection={(c) => {
        setCollections((prev) => [c, ...prev]);
        setAdding(false);
        setSelected(null);
        setOpenCollection(c.id);
      }}
    />
  ) : collection ? (
    <LibraryCollectionPanel
      key={`collection-${collection.id}`}
      c={collection}
      canEdit={canEdit}
      onChanged={replaceCollection}
      onRemoved={(id) => {
        setCollections((prev) => prev.filter((x) => x.id !== id));
        setDocuments((prev) => (prev ?? []).filter((x) => x.collection_id !== id));
        setOpenCollection(null);
      }}
    />
  ) : doc ? (
    <LibraryDetail
      key={doc.id}
      doc={doc}
      canEdit={canEdit}
      tab={detail.tab ?? "overview"}
      onTab={detail.setTab}
      onChanged={replace}
      onDuplicate={
        canEdit
          ? (d) => {
              setSelected(null);
              setWriting({ copyOf: d, saved: null });
            }
          : undefined
      }
      onRemoved={(id) => {
        setDocuments((prev) => (prev ?? []).filter((x) => x.id !== id));
        setSelected(null);
      }}
    />
  ) : null;

  return (
    <div className="page page-sticky-head" data-tour="reference-library">
      <div className="page-header">
        {/* REQ-2277 (amended 2026-12-22): the status pills on the filter's line. */}
        <FilterLine
          filter={
            <FilterInput
              value={search}
              onChange={setSearch}
              placeholder={t("referenceLibrary.filterPlaceholder")}
              testId="reflib-filter"
              remember="library"
            />
          }
          counts={
            <CountStrip
              items={counted}
              status={{
                of: documentStatusOf,
                values: [
                  { value: "kept", label: t("referenceLibrary.statusKept"), color: "green" },
                  {
                    value: "proposed",
                    label: t("referenceLibrary.statusProposed"),
                    color: "yellow",
                  },
                ],
                active: documentStatus,
                onSelect: setDocumentStatus,
              }}
              testId="reflib-counts"
            />
          }
        />
        <PageActions>
          <PageCommand
            description={t("pageCommands.reviewsDue")}
            docs="ontology/#finding-terms-in-documents-and-tables"
          >
            <Checkbox
              label={t("referenceLibrary.reviewsDueOnly")}
              checked={reviewsDueOnly}
              onChange={(e) => setReviewsDueOnly(e.currentTarget.checked)}
              styles={{ label: { whiteSpace: "nowrap" } }}
              data-testid="reflib-reviews-due-only"
            />
          </PageCommand>
          {canEdit && !adding && (
            <PageCommand
              description={t("pageCommands.addDocument")}
              docs="ontology/#finding-terms-in-documents-and-tables"
            >
              <CreateButton
                label={t("referenceLibrary.add")}
                data-testid="reflib-add"
                onClick={() =>
                  leave.guard(() => {
                    setWriting(null);
                    setAdding(true);
                    setSelected(null);
                  })
                }
              />
            </PageCommand>
          )}
          {canEdit && writing === null && (
            <PageCommand
              description={t("pageCommands.writeDocument")}
              docs="ontology/#finding-terms-in-documents-and-tables"
            >
              <Button
                variant="default"
                data-testid="reflib-write"
                onClick={() =>
                  leave.guard(() => {
                    setAdding(false);
                    setOpenCollection(null);
                    setSelected(null);
                    setWriting({ copyOf: null, saved: null });
                  })
                }
              >
                {t("referenceLibrary.write")}
              </Button>
            </PageCommand>
          )}
        </PageActions>
      </div>
      <Text c="dimmed" size="sm" mb="sm" data-testid="reflib-why">
        {t("referenceLibrary.why")}
      </Text>
      {error && (
        <Alert color="red" icon={<TriangleAlert size={16} />} mb="sm" data-testid="reflib-error">
          {error}
        </Alert>
      )}
      <SplitPane
        outOfList={detail.outOfList}
        testId="reflib-split"
        storageKey="provisa.referenceLibrary.detailWidth"
        title={
          writing
            ? writing.saved
              ? t("referenceLibrary.editDialogTitle", { title: writing.saved.title })
              : t("referenceLibrary.writeDialogTitle")
            : adding
              ? t("referenceLibrary.addTitle")
              : (collection?.title ?? doc?.title ?? "")
        }
        onClose={() => {
          if (writing) {
            closeWriting();
            return;
          }
          setAdding(false);
          setSelected(null);
          setOpenCollection(null);
        }}
        closeOnEscape={!adding}
        leave={leave}
        labels={{
          panel: t("referenceLibrary.detailPanel"),
          resize: t("tablesPage.resizeDetail"),
          expand: t("tablesPage.expandDetail"),
          restore: t("tablesPage.restoreDetail"),
          close: t("tablesPage.closeDetail"),
          backToList: t("tablesPage.backToList"),
        }}
        list={
          <>
            <LibraryCollectionList
              collections={collections}
              selected={adding || writing ? null : openCollection}
              onSelect={(id) =>
                leave.guard(() => {
                  setWriting(null);
                  setAdding(false);
                  setSelected(null);
                  setOpenCollection(openCollection === id ? null : id);
                })
              }
            />
            <ListTable testId="reflib-table">
              <ListHead
                sortGroup={sortGroup}
                columns={[
                  { col: "title" },
                  { col: "source" },
                  { col: "index" },
                  { col: "readers" },
                  { col: "changed" },
                ]}
              />
              <Table.Tbody>
                {filtered.length === 0 && (
                  <ListEmpty colSpan={5} testId="reflib-empty">
                    {/* A list a filter emptied says so, never that the library is empty. */}
                    {(documents ?? []).length === 0
                      ? t("referenceLibrary.empty")
                      : t("referenceLibrary.noMatch")}
                  </ListEmpty>
                )}
                <ListItems
                  state={sortGroup}
                  colSpan={5}
                  rowKey={(d) => String(d.id)}
                  render={(d) => (
                    <React.Fragment key={d.id}>
                      <ListRow
                        testId={`reflib-row-${d.id}`}
                        // REQ-2201: a demo's tour points at a document by the address it was read from.
                        data-reflib-source={documentMark(d.source)}
                        selected={selected === d.id && !adding && !writing}
                        onClick={() => {
                          setWriting(null);
                          setAdding(false);
                          setOpenCollection(null);
                          setSelected(selected === d.id ? null : d.id);
                        }}
                      >
                        <Table.Td>
                          <Group gap={6} wrap="nowrap">
                            <Text size="sm" fw={600}>
                              {d.title}
                            </Text>
                            {d.status === "proposed" && <DocumentStatusBadge status={d.status} />}
                          </Group>
                        </Table.Td>
                        <Table.Td>
                          <Text size="xs" ff="monospace" style={{ wordBreak: "break-all" }}>
                            {d.source}
                          </Text>
                        </Table.Td>
                        <Table.Td>
                          <Group gap={4} wrap="wrap">
                            <IndexBadge doc={d} testId={`reflib-index-${d.id}`} />
                          </Group>
                        </Table.Td>
                        <Table.Td>
                          <ReaderBadges domains={d.domains} />
                        </Table.Td>
                        <Table.Td>
                          <Text size="xs">{when(addedOrRefreshed(d), i18n.language)}</Text>
                        </Table.Td>
                      </ListRow>
                    </React.Fragment>
                  )}
                />
              </Table.Tbody>
            </ListTable>
            <ListPager state={sortGroup} />
          </>
        }
      >
        {panel}
      </SplitPane>
    </div>
  );
}
