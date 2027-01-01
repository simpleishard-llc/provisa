// Copyright (c) 2026 Kenneth Stott
// Canary: e15b7c30-94d2-4f6a-a3b8-07c6d2e9f4a1
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2185: a library document in the Library page's panel, in the same section tabs for reading
// and for changing it: overview and status; sections and passages; what cites it, a citation whose
// words the document no longer holds flagged; and who reads it. Only the library-editing right
// sees the actions and the readers form.
// REQ-2185 (amended 2026-12-19): a written document's Edit (and a folder's Markdown file on a mount
// Provisa writes to) turns the Overview into the Markdown form (LibraryWriteForm), in place; the
// other sections wait until it is left, and its Save and Cancel take the head's actions.

import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  ActionIcon,
  Alert,
  Anchor,
  Badge,
  Button,
  FileButton,
  Group,
  Stack,
  Table,
  Tabs,
  Text,
} from "@mantine/core";
import { DetailTabList } from "../../components/detail/DetailTabList";
import { DataMultiSelect as MultiSelect } from "../../components/Select";
import { Check, Pencil, RefreshCw, RotateCw, Send, TriangleAlert, Upload, X } from "lucide-react";
import {
  fetchCitedBy,
  fetchLibraryDocument,
  keepLibraryDocument,
  refreshLibraryDocument,
  removeLibraryDocument,
  requestLibraryDomains,
  retryLibraryDocument,
  setLibraryDomains,
  uploadLibraryVersion,
  type LibraryAssignmentCitedBy,
  type LibraryCitedBy,
  type LibraryDocument,
  type LibraryDocumentDetail,
} from "../../api/referenceLibrary";
import { scopeChange } from "../../components/admin/referenceScope";
import { ListPager } from "../../components/list/ListTable";
import { useListPage } from "../../components/list/useListSortGroup";
import { DetailFields } from "../../components/detail/DetailFields";
import { FormField, FormFooter, FormLayout } from "../../components/form/FormLayout";
import { PanelDelete } from "../../components/list/PanelDelete";
import { PanelDuplicate } from "../../components/list/PanelDuplicate";
import { ModalLayout } from "../../components/modal/ModalLayout";
import { PanelActions } from "../../components/list/SplitPane";
import { TagControl } from "../../components/TagControl";
import { objectHref, sectionOf } from "../../components/tagObjectLink";
import { detailHref } from "../../components/list/useDetailParam";
import { Link, useSearchParams } from "react-router-dom";
import { sectionMark } from "../../lib/entityHref";
import { Tip } from "../../components/Tip";
import { DocumentStatusBadge, IndexBadge, ReaderBadges } from "./LibraryBadges";
import { ACCEPT, useReaderOptions, when } from "./libraryParts";
import { CorrectReadingProfile, ReadingSummary } from "./LibraryReading";
import { DocumentTermsFound } from "./LibraryTerms";
import { LibraryWriteForm } from "./LibraryWriteForm";

function message(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

/** Whether passage ``i`` is the first of its section: the one before it is of another section. */
function opensSection(passages: LibraryDocumentDetail["passage_list"], i: number): boolean {
  if (i === 0) return true;
  const [before, p] = [passages[i - 1], passages[i]];
  return before.heading_path !== p.heading_path || (!p.section && before.page !== p.page);
}

function SectionsTab({
  doc,
  detail,
}: {
  doc: LibraryDocument;
  detail: LibraryDocumentDetail | null;
}) {
  const { t } = useTranslation();
  // REQ-2208: a link to a section (entityHref's ``section``) names it as ``at``: its first
  // passage is marked and brought into view.
  const [params] = useSearchParams();
  const at = params.get("at");
  const marked = useRef<HTMLDivElement | null>(null);
  const atIndex =
    at === null || detail === null
      ? -1
      : detail.passage_list.findIndex(
          (p, i) =>
            opensSection(detail.passage_list, i) &&
            sectionMark(p.section || null, p.section ? null : p.page) === at,
        );
  // REQ-2367: a long document's passages draw a page at a time, first the one the link names.
  const page = useListPage(detail?.passage_list ?? [], "reflib-passages", {
    of: doc.id,
    open: at === null ? null : { key: at, index: atIndex },
  });
  useEffect(() => {
    if (atIndex >= 0) marked.current?.scrollIntoView({ block: "center" });
  }, [atIndex]);
  if (doc.index_status !== "ready") {
    return (
      <Text size="sm" c="dimmed" data-testid="reflib-not-indexed">
        {t("referenceLibrary.notYetIndexed")}
      </Text>
    );
  }
  if (detail === null) {
    return (
      <Text size="sm" c="dimmed">
        {t("referenceLibrary.loadingPassages")}
      </Text>
    );
  }
  return (
    <Stack gap="xs" data-testid="reflib-passages">
      {page.rows
        .map((p, n) => ({ p, i: page.first + n }))
        .map(({ p, i }) => (
          <div
            key={p.ordinal}
            className="reflib-passage"
            ref={i === atIndex ? marked : undefined}
            style={
              i === atIndex
                ? {
                    borderLeft: "3px solid var(--mantine-primary-color-filled)",
                    paddingLeft: "var(--mantine-spacing-xs)",
                  }
                : undefined
            }
            data-testid={i === atIndex ? "reflib-section-at" : undefined}
          >
            <Group gap="xs" wrap="nowrap">
              <Text size="xs" c="dimmed">
                {[
                  p.heading_path,
                  p.page !== null ? t("referenceLibrary.page", { page: p.page }) : null,
                ]
                  .filter(Boolean)
                  .join(" · ") || t("referenceLibrary.noSection")}
              </Text>
              {/* REQ-2208: a section's tags, at the first of its passages. A section is named by its
                heading, or by its page when it has none; one with neither is the document's
                untitled opening, tagged as the document. */}
              {opensSection(detail.passage_list, i) && (p.section || p.page !== null) && (
                <TagControl
                  objectType="section"
                  documentId={doc.id}
                  sectionHeading={p.section || null}
                  sectionPage={p.section ? null : p.page}
                />
              )}
            </Group>
            <Text size="sm" lineClamp={4} style={{ whiteSpace: "pre-wrap" }}>
              {/* REQ-2389: a passage cut from inside a paragraph continues the one before it. */}
              {p.continues ? `… ${p.text}` : p.text}
            </Text>
          </div>
        ))}
      <ListPager state={page.state} />
    </Stack>
  );
}

function CitedByTab({ cited }: { cited: LibraryCitedBy | null }) {
  const { t } = useTranslation();
  // REQ-2367: the citing terms are one list, and the citing tags (their definitions, then where
  // each is put) another; each draws a page at a time.
  const terms = useListPage(cited?.terms ?? [], "reflib-cited-by");
  const tagged = useListPage<
    { tag: LibraryCitedBy["tags"][number] } | { assignment: LibraryAssignmentCitedBy }
  >(
    [
      ...(cited?.tags ?? []).map((tag) => ({ tag })),
      ...(cited?.tag_assignments ?? []).map((assignment) => ({ assignment })),
    ],
    "reflib-cited-by-tags",
  );
  if (cited === null) {
    return (
      <Text size="sm" c="dimmed">
        {t("referenceLibrary.loadingPassages")}
      </Text>
    );
  }
  const [tags, assignments] = [cited.tags, cited.tag_assignments];
  if (cited.terms.length === 0 && tags.length === 0 && assignments.length === 0) {
    return (
      <Text size="sm" c="dimmed" data-testid="reflib-cited-empty">
        {t("referenceLibrary.citedByEmpty")}
      </Text>
    );
  }
  const where = (c: {
    heading_path: string | null;
    section_heading: string | null;
    section_page: number | null;
  }) =>
    c.heading_path ??
    c.section_heading ??
    (c.section_page !== null
      ? t("tagCitations.page", { page: c.section_page })
      : t("tagCitations.citedByWholeDocument"));
  // A tagged object by the name the server gives it; a section's after its document's title, a
  // row rule's (its target) with its role.
  const targetName = (c: LibraryAssignmentCitedBy) => {
    if (c.rls_rule !== null)
      return `${c.object_name} · ${t("tagsTab.scope_role")} ${c.rls_rule.role_id}`;
    if (c.object_type !== "section") return c.object_name;
    const { heading, page } = sectionOf(c.object_key);
    return `${c.object_name} · ${heading ?? t("tagCitations.page", { page })}`;
  };
  const mark = (c: { state: string; needs_review: boolean }) =>
    c.needs_review && (
      <Badge
        size="xs"
        variant="light"
        color={c.state === "drifted" ? "orange" : "red"}
        data-testid={`reflib-cite-${c.state}`}
      >
        {t(c.state === "drifted" ? "referenceLibrary.citedByDrifted" : "tagCitations.citedByGone")}
      </Badge>
    );
  return (
    <Stack gap="md">
      {cited.terms.length > 0 && (
        <div>
          <Table data-testid="reflib-cited-by">
            <Table.Thead>
              <Table.Tr>
                <Table.Th>{t("referenceLibrary.citedByTerm")}</Table.Th>
                <Table.Th>{t("referenceLibrary.citedByWhere")}</Table.Th>
                <Table.Th>{t("referenceLibrary.citedByQuote")}</Table.Th>
              </Table.Tr>
            </Table.Thead>
            <Table.Tbody>
              {terms.rows.map((c) => (
                <Table.Tr
                  key={`${c.term_id}-${c.ordinal}-${c.quote}`}
                  data-testid={`reflib-cite-${c.term_id}`}
                >
                  <Table.Td>
                    <Group gap={4} wrap="wrap">
                      <Text size="sm">{c.term}</Text>
                      {c.state === "drifted" && (
                        <Tip text={t("referenceLibrary.citedByDriftedHelp")}>
                          <Badge
                            size="xs"
                            variant="light"
                            color="orange"
                            data-testid="reflib-drifted"
                          >
                            {t("referenceLibrary.citedByDrifted")}
                          </Badge>
                        </Tip>
                      )}
                    </Group>
                  </Table.Td>
                  <Table.Td>
                    <Text size="xs" c="dimmed">
                      {[
                        c.heading_path,
                        c.page !== null ? t("referenceLibrary.page", { page: c.page }) : null,
                      ]
                        .filter(Boolean)
                        .join(" · ") || t("referenceLibrary.noSection")}
                    </Text>
                  </Table.Td>
                  <Table.Td>
                    <Text size="sm" lineClamp={3}>
                      {c.quote}
                    </Text>
                  </Table.Td>
                </Table.Tr>
              ))}
            </Table.Tbody>
          </Table>
          <ListPager state={terms.state} />
        </div>
      )}
      {(tags.length > 0 || assignments.length > 0) && (
        <div>
          <Table data-testid="reflib-cited-by-tags">
            <Table.Thead>
              <Table.Tr>
                <Table.Th>{t("tagCitations.citedByTag")}</Table.Th>
                <Table.Th>{t("tagCitations.citedByOn")}</Table.Th>
                <Table.Th>{t("referenceLibrary.citedByWhere")}</Table.Th>
              </Table.Tr>
            </Table.Thead>
            <Table.Tbody>
              {tagged.rows
                .flatMap((r) => ("tag" in r ? [r.tag] : []))
                .map((c) => (
                  <Table.Tr
                    key={`def-${c.tag_id}-${c.section_heading}-${c.section_page}`}
                    data-testid={`reflib-cite-tag-${c.tag_id}`}
                  >
                    <Table.Td>
                      <Group gap={4} wrap="wrap">
                        <Anchor size="sm" component={Link} to={detailHref("tags", c.tag_id)}>
                          {c.tag_id}
                        </Anchor>
                        {mark(c)}
                      </Group>
                    </Table.Td>
                    <Table.Td>
                      <Text size="xs" c="dimmed">
                        {t("tagCitations.citedByDefinition")}
                      </Text>
                    </Table.Td>
                    <Table.Td>
                      <Text size="xs">{where(c)}</Text>
                    </Table.Td>
                  </Table.Tr>
                ))}
              {tagged.rows
                .flatMap((r) => ("assignment" in r ? [r.assignment] : []))
                .map((c) => (
                  <Table.Tr
                    key={`on-${c.tag_id}-${c.object_key}-${c.section_heading}-${c.section_page}`}
                    data-testid={`reflib-cite-assignment-${c.tag_id}-${c.object_key}`}
                  >
                    <Table.Td>
                      <Group gap={4} wrap="wrap">
                        <Anchor
                          size="sm"
                          component={Link}
                          to={detailHref("tags", c.tag_id.split(":")[0])}
                        >
                          {c.tag_id}
                        </Anchor>
                        {mark(c)}
                      </Group>
                    </Table.Td>
                    <Table.Td>
                      <Anchor
                        size="xs"
                        component={Link}
                        to={objectHref(c.object_type, c.object_key)}
                      >
                        {t(`tagsTab.scope_${c.object_type}`)} · {targetName(c)}
                      </Anchor>
                    </Table.Td>
                    <Table.Td>
                      <Text size="xs">{where(c)}</Text>
                    </Table.Td>
                  </Table.Tr>
                ))}
            </Table.Tbody>
          </Table>
          <ListPager state={tagged.state} />
        </div>
      )}
    </Stack>
  );
}

/** REQ-2282: a person who lacks the table registration right in a domain asks the org admins for
 * the document's new domain set, by the ordinary request (Requests page); its approval applies it.
 * The dialog offers every domain, as the request may name any. */
function RequestReaders({
  doc,
  options,
}: {
  doc: LibraryDocument;
  options: { value: string; label: string }[];
}) {
  const { t } = useTranslation();
  const [opened, setOpened] = useState(false);
  const [domains, setDomains] = useState<string[]>(doc.domains);
  const [problem, setProblem] = useState("");
  const [sent, setSent] = useState<number | null>(null);
  const changed =
    domains.length !== doc.domains.length || domains.some((d) => !doc.domains.includes(d));

  const close = () => {
    setOpened(false);
    setProblem("");
  };
  const send = async () => {
    setProblem("");
    try {
      const raised = await requestLibraryDomains(doc.id, domains);
      setSent(raised.id);
      setOpened(false);
    } catch (e) {
      setProblem(message(e));
    }
  };

  return (
    <Stack gap="xs">
      <Group>
        <Button
          variant="default"
          leftSection={<Send size={14} />}
          data-testid="reflib-request-domains"
          onClick={() => {
            setDomains(doc.domains);
            setOpened(true);
          }}
        >
          {t("referenceLibrary.requestReaders")}
        </Button>
      </Group>
      {sent !== null && (
        <Alert color="blue" data-testid="reflib-request-sent">
          {t("referenceLibrary.requestReadersSent", { id: sent })}{" "}
          <Anchor component={Link} to={detailHref("requests", sent)}>
            {t("referenceLibrary.requestReadersView")}
          </Anchor>
        </Alert>
      )}
      <ModalLayout
        opened={opened}
        onClose={close}
        title={t("referenceLibrary.requestReaders")}
        data-testid="reflib-request-dialog"
      >
        <FormLayout>
          <FormField
            docs="admin/#readers-of-a-library-document"
            help={t("referenceLibrary.requestReadersHelp")}
            size="long"
          >
            <MultiSelect
              label={t("referenceLibrary.fieldReaders")}
              data-testid="reflib-request-domains-select"
              data={options}
              value={domains}
              onChange={(v) => setDomains(scopeChange(domains, v))}
              searchable
            />
          </FormField>
          <FormFooter
            onSave={send}
            onCancel={close}
            problem={problem || undefined}
            saveProps={{
              "data-testid": "reflib-request-send",
              disabled: !changed || domains.length === 0,
            }}
          />
        </FormLayout>
      </ModalLayout>
    </Stack>
  );
}

function ReadersTab({
  doc,
  canEdit,
  onChanged,
}: {
  doc: LibraryDocument;
  canEdit: boolean;
  onChanged: (d: LibraryDocument) => void;
}) {
  const { t } = useTranslation();
  const { options, everyOption, lacksRight, error: optionsError } = useReaderOptions(doc.domains);
  const [readers, setReaders] = useState<string[]>(doc.domains);
  const [saving, setSaving] = useState(false);
  const [problem, setProblem] = useState("");
  const changed =
    readers.length !== doc.domains.length || readers.some((d) => !doc.domains.includes(d));
  const request = lacksRight ? <RequestReaders doc={doc} options={everyOption} /> : null;

  if (!canEdit) {
    return (
      <Stack gap="sm">
        <DetailFields
          testId={`reflib-readers-${doc.id}`}
          fields={[
            {
              label: t("referenceLibrary.fieldReaders"),
              value: <ReaderBadges domains={doc.domains} />,
            },
          ]}
        />
        {request}
      </Stack>
    );
  }

  const save = async () => {
    setSaving(true);
    setProblem("");
    try {
      onChanged(await setLibraryDomains(doc.id, readers));
    } catch (e) {
      setProblem(message(e));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Stack gap="sm">
      <FormLayout>
        <FormField
          docs="admin/#tags-library-sections-and-objects"
          help={t("referenceLibrary.readersHelp")}
          size="long"
        >
          <MultiSelect
            label={t("referenceLibrary.fieldReaders")}
            data-testid="reflib-domains"
            data={options}
            error={optionsError || undefined}
            value={readers}
            onChange={(v) => setReaders(scopeChange(readers, v))}
            searchable
          />
        </FormField>
        <FormFooter
          saving={saving}
          onSave={save}
          problem={problem || undefined}
          saveProps={{
            "data-testid": "reflib-domains-save",
            disabled: !changed || readers.length === 0,
          }}
        />
      </FormLayout>
      {request}
    </Stack>
  );
}

export function LibraryDetail({
  doc,
  canEdit,
  tab,
  onTab,
  onChanged,
  onDuplicate,
  onRemoved,
}: {
  doc: LibraryDocument;
  canEdit: boolean;
  /** The tab shown, as the address names it (useDetailParam): a link opens a section's tab. */
  tab: string;
  onTab: (tab: string) => void;
  onChanged: (d: LibraryDocument) => void;
  /** Open a new written document copied from this written one, in the Markdown editor. */
  onDuplicate?: (d: LibraryDocument) => void;
  onRemoved: (id: number) => void;
}) {
  const { t, i18n } = useTranslation();
  const [detail, setDetail] = useState<LibraryDocumentDetail | null>(null);
  const [cited, setCited] = useState<LibraryCitedBy | null>(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  // The Overview is the Markdown form (REQ-2185, amended 2026-12-19).
  const [editing, setEditing] = useState(false);
  const ready = doc.index_status === "ready";

  useEffect(() => {
    if (!ready) return;
    let live = true;
    fetchLibraryDocument(doc.id)
      .then((d) => live && setDetail(d))
      .catch((e) => live && setError(message(e)));
    fetchCitedBy(doc.id)
      .then((c) => live && setCited(c))
      .catch((e) => live && setError(message(e)));
    return () => {
      live = false;
    };
    // The passages and their citations change with the content: read again on refresh or replace.
  }, [doc.id, doc.refreshed_at, doc.replaced_at, ready]);

  const act = async (name: string, run: () => Promise<LibraryDocument>) => {
    setBusy(name);
    setError("");
    try {
      onChanged(await run());
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy("");
    }
  };

  const remove = async () => {
    setError("");
    await removeLibraryDocument(doc.id);
    onRemoved(doc.id);
  };

  const proposed = doc.status === "proposed";

  return (
    <Stack
      gap="sm"
      className={editing ? "reflib-fill" : undefined}
      data-testid={`reflib-detail-${doc.id}`}
    >
      {canEdit && !editing && (
        <PanelActions>
          <fieldset className="panel-action-set">
            <Group gap="xs">
              {doc.index_status === "failed" && (
                <Tip text={t("referenceLibrary.retry")} named>
                  <ActionIcon
                    data-changes="true"
                    aria-label={t("referenceLibrary.retry")}
                    data-testid="reflib-retry"
                    loading={busy === "retry"}
                    onClick={() => act("retry", () => retryLibraryDocument(doc.id))}
                  >
                    <RotateCw size={14} />
                  </ActionIcon>
                </Tip>
              )}
              {ready && proposed && (
                <Tip text={t("referenceLibrary.keep")} named>
                  <ActionIcon
                    data-changes="true"
                    color="green"
                    aria-label={t("referenceLibrary.keep")}
                    data-testid="reflib-keep"
                    loading={busy === "keep"}
                    onClick={() => act("keep", () => keepLibraryDocument(doc.id))}
                  >
                    <Check size={14} />
                  </ActionIcon>
                </Tip>
              )}
              {/* REQ-2185 (amended 2026-12-18): a written document is edited in the Markdown
                  editor, and takes no uploaded version; so is a folder's Markdown file on a
                  mount Provisa writes to (amended 2026-12-19). */}
              {ready && (doc.authored || detail?.editable === true) && (
                <Tip text={t("referenceLibrary.edit")} named>
                  <ActionIcon
                    aria-label={t("referenceLibrary.edit")}
                    data-testid="reflib-edit"
                    onClick={() => {
                      onTab("overview");
                      setEditing(true);
                    }}
                  >
                    <Pencil size={14} />
                  </ActionIcon>
                </Tip>
              )}
              {ready && doc.authored && onDuplicate && (
                <PanelDuplicate
                  name={doc.title}
                  onDuplicate={() => onDuplicate(doc)}
                  testId="reflib-duplicate"
                />
              )}
              {/* REQ-2389: a folder's or repository's file is read again by a rescan of it. */}
              {ready &&
                doc.collection_id === null &&
                !doc.authored &&
                (doc.source_kind === "url" ? (
                  <Tip text={t("referenceLibrary.refresh")} named>
                    <ActionIcon
                      data-changes="true"
                      aria-label={t("referenceLibrary.refresh")}
                      data-testid="reflib-refresh"
                      loading={busy === "refresh"}
                      onClick={() => act("refresh", () => refreshLibraryDocument(doc.id))}
                    >
                      <RefreshCw size={14} />
                    </ActionIcon>
                  </Tip>
                ) : (
                  <FileButton
                    accept={ACCEPT}
                    onChange={(file) =>
                      file && act("version", () => uploadLibraryVersion(doc.id, file))
                    }
                  >
                    {(props) => (
                      <Tip text={t("referenceLibrary.uploadVersion")} named>
                        <ActionIcon
                          {...props}
                          aria-label={t("referenceLibrary.uploadVersion")}
                          data-testid="reflib-upload-version"
                          loading={busy === "version"}
                        >
                          <Upload size={14} />
                        </ActionIcon>
                      </Tip>
                    )}
                  </FileButton>
                ))}
              {/* REQ-2198: resolves once the document is out of the list. */}
              <PanelDelete
                itemKey={String(doc.id)}
                title={
                  proposed ? t("referenceLibrary.discardTitle") : t("referenceLibrary.removeTitle")
                }
                consequence={
                  proposed
                    ? t("referenceLibrary.discardConsequence", { title: doc.title })
                    : t("referenceLibrary.removeConsequence", { title: doc.title })
                }
                confirmLabel={
                  proposed ? t("referenceLibrary.discard") : t("referenceLibrary.remove")
                }
                ariaLabel={proposed ? t("referenceLibrary.discard") : t("referenceLibrary.remove")}
                icon={proposed ? <X size={14} /> : undefined}
                testId={proposed ? "reflib-discard" : "reflib-remove"}
                confirmTestId="reflib-confirm"
                onDelete={remove}
              />
            </Group>
          </fieldset>
        </PanelActions>
      )}
      {error && (
        <Alert color="red" icon={<TriangleAlert size={16} />} data-testid="reflib-detail-error">
          {error}
        </Alert>
      )}
      <Tabs
        value={editing ? "overview" : tab}
        onChange={(next) => next !== null && onTab(next)}
        keepMounted={false}
        className={editing ? "reflib-fill" : undefined}
      >
        <DetailTabList aria-label={t("referenceLibrary.detailPanel")}>
          <Tabs.Tab value="overview" data-testid="reflib-tab-overview">
            {t("referenceLibrary.tabOverview")}
          </Tabs.Tab>
          <Tabs.Tab value="sections" disabled={editing} data-testid="reflib-tab-sections">
            {t("referenceLibrary.tabSections")}
          </Tabs.Tab>
          <Tabs.Tab
            value="cited"
            disabled={editing}
            data-testid="reflib-tab-cited"
            rightSection={
              cited && cited.drifted > 0 ? (
                <Badge
                  size="xs"
                  color="orange"
                  circle
                  aria-label={t("referenceLibrary.citedByDriftedCount", { n: cited.drifted })}
                  data-testid="reflib-drifted-count"
                >
                  {cited.drifted}
                </Badge>
              ) : undefined
            }
          >
            {t("referenceLibrary.tabCitedBy")}
          </Tabs.Tab>
          <Tabs.Tab value="readers" disabled={editing} data-testid="reflib-tab-readers">
            {t("referenceLibrary.tabReaders")}
          </Tabs.Tab>
        </DetailTabList>
        <Tabs.Panel value="overview" pt="sm" className={editing ? "reflib-fill" : undefined}>
          {editing ? (
            <LibraryWriteForm doc={doc} onSaved={onChanged} onClose={() => setEditing(false)} />
          ) : (
            <DetailFields
              testId={`reflib-read-${doc.id}`}
              fields={[
                { label: t("referenceLibrary.fieldTitle"), value: doc.title },
                {
                  label: t("referenceLibrary.fieldSource"),
                  value:
                    doc.source_kind === "url" ? (
                      <a href={doc.source} target="_blank" rel="noreferrer">
                        {doc.source}
                      </a>
                    ) : (
                      doc.source
                    ),
                },
                { label: t("referenceLibrary.fieldIndex"), value: <IndexBadge doc={doc} /> },
                // REQ-2389 (amended 2026-12-19): how a PDF's or plain text's structure was read,
                // and a steward's correction of its reading profile.
                ...(detail?.reading
                  ? [
                      {
                        label: t("referenceLibrary.fieldStructure"),
                        value: (
                          <Stack gap="xs">
                            <ReadingSummary reading={detail.reading} />
                            {canEdit && detail.reading.correctable && (
                              <CorrectReadingProfile
                                documentId={doc.id}
                                mediaType={detail.media_type}
                                reading={detail.reading}
                                onCorrected={() =>
                                  fetchLibraryDocument(doc.id)
                                    .then(setDetail)
                                    .catch((e) => setError(message(e)))
                                }
                              />
                            )}
                          </Stack>
                        ),
                      },
                    ]
                  : []),
                // REQ-2185 (amended 2026-12-19): why a folder's file is not edited here.
                ...(doc.collection_id !== null && detail?.read_only_reason
                  ? [
                      {
                        label: t("referenceLibrary.fieldReadOnly"),
                        value: (
                          <Text size="sm" data-testid="reflib-read-only-reason">
                            {detail.read_only_reason}
                          </Text>
                        ),
                      },
                    ]
                  : []),
                ...(doc.index_error
                  ? [{ label: t("referenceLibrary.fieldIndexError"), value: doc.index_error }]
                  : []),
                // REQ-2185 (amended 2026-12-24): what came of the search for its terms.
                ...(ready
                  ? [
                      {
                        label: t("referenceLibrary.fieldTerms"),
                        value: <DocumentTermsFound doc={doc} canReview={canEdit} />,
                      },
                    ]
                  : []),
                {
                  label: t("referenceLibrary.fieldStatus"),
                  value: <DocumentStatusBadge status={doc.status} />,
                },
                // REQ-2208: the registry's tags on the document, the chip every taggable object has.
                {
                  label: t("referenceLibrary.fieldTags"),
                  value: <TagControl objectType="document" documentId={doc.id} />,
                },
                { label: t("referenceLibrary.fieldPassages"), value: String(doc.passages) },
                {
                  label: t("referenceLibrary.fieldAdded"),
                  value: when(doc.added_at, i18n.language),
                },
                {
                  label: t("referenceLibrary.fieldRefreshed"),
                  value: when(doc.refreshed_at, i18n.language),
                },
                {
                  label: t("referenceLibrary.fieldReplaced"),
                  value: when(doc.replaced_at, i18n.language),
                },
              ]}
            />
          )}
        </Tabs.Panel>
        <Tabs.Panel value="sections" pt="sm">
          <SectionsTab doc={doc} detail={detail} />
        </Tabs.Panel>
        <Tabs.Panel value="cited" pt="sm">
          <CitedByTab cited={cited} />
        </Tabs.Panel>
        <Tabs.Panel value="readers" pt="sm">
          <ReadersTab doc={doc} canEdit={canEdit} onChanged={onChanged} />
        </Tabs.Panel>
      </Tabs>
    </Stack>
  );
}
