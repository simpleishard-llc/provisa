// Copyright (c) 2026 Kenneth Stott
// Canary: c57ff3a3-2956-4fa0-b0e0-9ba42c9e1251
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1387: admin business-glossary curation. Terms are lifecycle-managed by
// the semantic layer (created/linked and removed/deprecated with the model);
// this tab carries the human curation — rename, definitions, ref moves,
// experts, abstract terms and their typed edges.

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { ActionIcon, Alert, Badge, Button, Group, Loader, Menu, Stack, Table } from "@mantine/core";
import { ModalLayout } from "../modal/ModalLayout";
import { useNavigate, useSearchParams } from "react-router-dom";
import { notifications } from "@mantine/notifications";
import { ArrowLeft, BadgeCheck, Sparkles } from "lucide-react";
import { useScreenInputs } from "../../mcp/screenState";
import { GraphFavorite } from "../graph3d/GraphFavorite";
import { statesGraph } from "../graph3d/graphLink";
import { OntologyToggle, OntologyView } from "../graph3d/OntologyGraph";
import { FilterInput } from "./FilterInput";
import { TermEditForm } from "./TermEditForm";
import { TermDetailTabs } from "./TermEntityTab";
import { TermReadView } from "./TermReadView";
import { TermHeadActions } from "./TermHeadActions";
import { definitionLine, groundedLabel, termTexts } from "./termListText";
import { NewTermDialog, type NewTermSeed } from "./NewTermDialog";
import { TermRow } from "./TermRow";
import { RelatedToHint, RelatedToReviewModal } from "./relTypeGuide";
import { TermFilterControls } from "./TermFilterControls";
import { useListPlace } from "./useListPlace";
import { FilterLine } from "../list/FilterLine";
import { TermToReview, type FindingFix } from "./TermToReview";
import { TermImpactPreview } from "./TermImpactPreview";
import { defaultFindDomains, unlinkedTablesFixes, valueFindingFix } from "./termFindings";
import {
  linkedTermFilters,
  matchesTermFilters,
  TERM_FILTERS,
  TERM_STATUSES,
  withTermFilters,
  type TermListFilters,
} from "./termListFilters";
import { RetireTermDialog } from "./RetireTermDialog";
import { FindTermsDialog } from "./FindTermsDialog";
import { REVIEW_DRAFT_PARAM } from "../../lib/entityHref";
import { OPEN, useDialogParam } from "../modal/useDialogParam";
import { OntologyImportsView } from "./ontologyImport/OntologyImportsView";
import { ImportsToggle } from "./ontologyImport/ImportsToggle";
import { DeprecateTermDialog } from "./DeprecateTermDialog";
import { useUnassignTag } from "../../hooks/useTagQueries";
import { refusalError } from "../../i18n/serverMessage";
import { PageActions } from "../PageActions";
import { PageCommand } from "../PageCommand";
import { useGlossaryBulkGenerate } from "./useGlossaryBulkGenerate";
import {
  GLOSSARY_EXPERT_KINDS,
  GLOSSARY_REL_TYPES,
  approveGlossaryTerm,
  deleteGlossaryTerm,
  fetchGlossaryTerm,
  GlossaryTermGone,
  fetchGlossaryFindings,
  listAttributablePeople,
  type AttributablePerson,
  type GlossaryFinding,
} from "../../api/glossary";
import { useAuth } from "../../context/AuthContext";
import {
  ENTERPRISE_DOMAIN,
  onlyRelatedTo,
  orderRelTypes,
  termRole,
  type RelatedToReview,
} from "../../api/glossary";
import { useCapability } from "../../hooks/useCapability";
import { useDomainFilter } from "../../context/DomainFilterContext";
import { NEW_TERM_PARAM } from "../../lib/entityHref";
import { useViewDomains } from "../../lib/viewDomains";
import type {
  GlossaryTermDetail,
  ListedGlossaryTerm,
  TermGrounding,
  TermStatus,
} from "../../api/glossary";
import { FormFooter } from "../form/FormLayout";
import {
  domainNarrowing,
  filterNarrowing,
  leftOutOf,
  searchNarrowing,
  type Narrowing,
} from "../list/leftOut";
import { CountStrip } from "../list/CountStrip";
import { matchesQuery } from "../../lib/searchItems";
import { STATUS_COLOUR } from "../../types/lifecycle";
import { ListEmpty, ListHead, ListItems, ListPager, ListTable } from "../list/ListTable";
import { SplitPane } from "../list/SplitPane";
import { usePanelLeave } from "../list/panelLeave";
import { useDetailParam } from "../list/useDetailParam";
import { EmptyState } from "../list/EmptyState";
import { undoNarrowingAction } from "../list/emptyStateAction";
import { useTermTrail } from "./useTermTrail";
import { useListSortGroup, type ListColumn } from "../list/useListSortGroup";
import {
  readStoredBool,
  readStoredString,
  useGlossaryPanel,
  useReadableTerms,
  writeStored,
  writeStoredBool,
} from "./useGlossaryPanel";
import { assignableDomainIds } from "../../lib/internalDomains";
import { termLabel, termOptions } from "./termLabel";
import { CreateButton } from "../CreateButton";

/** The most room the definition column asks for: its first line fills what the others leave. */
const DEFINITION_CAP_PX = 720;

export function GlossaryTab() {
  const { t } = useTranslation();
  // REQ-1590: `glossary_read` opened this page; curation is the second right. Without it the term
  // list, definitions, refs, relationships and experts all still render — a reader came here to
  // look a term up — but every control that writes is withheld rather than disabled, because the
  // endpoints behind them answer 403 and a greyed-out button says nothing about why.
  const canEdit = useCapability("glossary_rw");
  const [searchParams, setSearchParams] = useSearchParams();
  // The page reopens as it was left: its view, search and filters are per-viewer preferences kept in
  // the browser. A deep link (?term=, ?search=) decides that visit instead, and is not saved over
  // them; only the reader's own changes are.
  const [readableTerms, readTerms] = useReadableTerms(); // REQ-2260, REQ-2277 rule 9
  // REQ-1592: the org's glossary owner. It is what admits a term to the enterprise scope ("*"),
  // so the option is offered only to a holder — the server refuses it to anyone else.
  const isOrgGlossaryOwner = useCapability("org_glossary_rw");
  const { activeOrgId } = useAuth();
  const {
    domains: filterDomains,
    domainsEnabled,
    domainsPending,
    ensureDomainChecked,
  } = useDomainFilter();
  // REQ-1591: the navbar selection is a VIEW preference, so it narrows the list and nothing else —
  // the server intersects it with role authority and can never widen (useViewDomains, the rule the
  // Ontology View follows too).
  const viewDomains = useViewDomains();
  const [terms, setTerms] = useState<ListedGlossaryTerm[]>([]);
  // The domains `terms` were read for: until they are the page's, the list is not yet
  // the one in view.
  const [termsScope, setTermsScope] = useState<string | null>(null);
  const [listLoading, setListLoading] = useState(true);
  // REQ-2259, REQ-2277: a link naming a list filter (a Context Health count) decides every filter
  // that visit, and the filters stay in its URL as they change; else they reopen as left.
  const [linked] = useState(() => linkedTermFilters(searchParams));
  const [query, setQueryState] = useState(
    () =>
      searchParams.get("search") ??
      (linked || statesGraph(searchParams) ? "" : readStoredString("glossary.search")) ??
      "",
  );
  const setQuery = (value: string) => {
    setQueryState(value);
    writeStored("glossary.search", value);
  };
  // REQ-2144: the list filtered by a term's status and, apart, by its grounding (REQ-1387). No
  // status shows every status; a link or a kept choice names one or, comma-separated, several.
  const [statusFilter, setStatusFilterState] = useState<TermStatus[]>(() =>
    linked
      ? linked.status
      : ((readStoredString("glossary.status") ?? "").split(",").filter(Boolean) as TermStatus[]),
  );
  const [groundingFilter, setGroundingFilterState] = useState<TermGrounding | null>(() =>
    linked ? linked.grounding : (readStoredString("glossary.grounding") as TermGrounding | null),
  );
  // REQ-1387: narrow the list to the terms an agent sees by name.
  const [agentVisibleOnly, setAgentVisibleOnlyState] = useState(() =>
    linked ? linked.agentVisible : readStoredBool("glossary.agentVisible", false),
  );
  // REQ-2146: narrow the list to the terms with findings.
  const [toReviewOnly, setToReviewOnlyState] = useState(() =>
    linked ? linked.toReview : readStoredBool("glossary.toReview", false),
  );
  // REQ-1387 (RELATED_TO HOLDS THE PLACE): narrow the list to the terms on a RELATED_TO edge, the
  // links that want review. A report's placeholder row opens the list with it on (REQ-1386).
  const [relatedToOnly, setRelatedToOnlyState] = useState(() =>
    linked ? linked.relatedTo : readStoredBool("glossary.relatedTo", false),
  );
  const filters = useMemo<TermListFilters>(
    () => ({
      status: statusFilter,
      grounding: groundingFilter,
      agentVisible: agentVisibleOnly,
      toReview: toReviewOnly,
      relatedTo: relatedToOnly,
    }),
    [statusFilter, groundingFilter, agentVisibleOnly, toReviewOnly, relatedToOnly],
  );
  const relink = (change: Partial<TermListFilters>) => {
    if (linked !== null) {
      setSearchParams((p) => withTermFilters(p, change), { replace: true });
    }
  };
  const setStatusFilter = (value: TermStatus[]) => {
    setStatusFilterState(value);
    writeStored("glossary.status", value.join(","));
    relink({ status: value });
  };
  const setGroundingFilter = (value: TermGrounding | null) => {
    setGroundingFilterState(value);
    writeStored("glossary.grounding", value ?? "");
    relink({ grounding: value });
  };
  const setAgentVisibleOnly = (on: boolean) => {
    setAgentVisibleOnlyState(on);
    writeStoredBool("glossary.agentVisible", on);
    relink({ agentVisible: on });
  };
  const setToReviewOnly = (on: boolean) => {
    setToReviewOnlyState(on);
    writeStoredBool("glossary.toReview", on);
    relink({ toReview: on });
  };
  const setRelatedToOnly = (on: boolean) => {
    setRelatedToOnlyState(on);
    writeStoredBool("glossary.relatedTo", on);
    relink({ relatedTo: on });
  };
  // The approval being confirmed, its impact shown first (REQ-2144).
  const [approveOpen, setApproveOpen] = useState(false);
  // The RELATED_TO edges the assistant just added, each with the shapes that may resolve it.
  const [review, setReview] = useState<RelatedToReview[]>([]);

  // The page's search, as on every list page, finds a term by every text its row shows (REQ-2143's
  // one syntax), over the terms already read.
  const searchedTerms = useMemo(
    () => terms.filter((term) => matchesQuery(termTexts(term, t), query)),
    [terms, query, t],
  );
  // REQ-2277 rule 9: a term is open only while it is a row of the list shown -- read for the
  // domains in view, then narrowed by the search and the filters.
  const displayedTerms = useMemo(
    () => searchedTerms.filter((term) => matchesTermFilters(term, filters)),
    [searchedTerms, filters],
  );
  // REQ-2277 (amended 2026-12-23): the list's columns. Beside an open term it draws the name alone,
  // under the same sort, grouping and page, so closing the term finds the list as it was.
  const termColumns = useMemo<ListColumn<ListedGlossaryTerm>[]>(
    () => [
      { key: "name", label: t("glossaryTab.colTerm"), sortValue: (term) => term.name },
      {
        key: "definition",
        label: t("glossaryTab.definitionLabel"),
        sortValue: (term) => definitionLine(term),
      },
      {
        key: "status",
        label: t("glossaryTab.statusLabel"),
        sortValue: (term) => t(`glossaryTab.status_${term.status}`),
        groupValue: (term) => t(`glossaryTab.status_${term.status}`),
      },
      {
        key: "grounded",
        label: t("glossaryTab.colGroundedTo"),
        sortValue: (term) => groundedLabel(term, t),
        groupValue: (term) => t(`glossaryTab.groundingValue_${term.grounding}`),
      },
      {
        key: "relationships",
        label: t("glossaryTab.relationshipsTitle"),
        sortValue: (term) => term.relationships,
      },
    ],
    [t],
  );
  // REQ-2367: the term list pages like every list; filters act on every term, not the page shown.
  const termList = useListSortGroup(displayedTerms, termColumns, "glossary-terms");
  const listScope = JSON.stringify(viewDomains && [...viewDomains]);
  // An enterprise term is in every domain's view.
  const domainNarrowed = domainNarrowing<ListedGlossaryTerm>(
    t,
    viewDomains,
    ensureDomainChecked,
    (term) => term.domains.filter((d) => d !== ENTERPRISE_DOMAIN),
  );
  const filterLabels: Record<keyof TermListFilters, string> = {
    status: t("glossaryTab.filterStatus"),
    grounding: t("glossaryTab.filterGrounding"),
    agentVisible: t("glossaryTab.agentVisibleOnly"),
    toReview: t("glossaryTab.toReview"),
    relatedTo: t("glossaryTab.relatedToOnly"),
  };
  const clearFilter: Record<keyof TermListFilters, () => void> = {
    status: () => setStatusFilter([]),
    grounding: () => setGroundingFilter(null),
    agentVisible: () => setAgentVisibleOnly(false),
    toReview: () => setToReviewOnly(false),
    relatedTo: () => setRelatedToOnly(false),
  };
  const termFilterNarrowings = (Object.keys(TERM_FILTERS) as (keyof TermListFilters)[]).map(
    (name) =>
      filterNarrowing<ListedGlossaryTerm>(
        t,
        TERM_FILTERS[name].on(filters),
        filterLabels[name],
        (term) => TERM_FILTERS[name].keeps(term, filters),
        clearFilter[name],
      ),
  );
  const termNarrowings: (Narrowing<ListedGlossaryTerm> | null)[] = [
    domainNarrowed,
    searchNarrowing<ListedGlossaryTerm>(
      t,
      query,
      () => setQuery(""),
      (term) => termTexts(term, t),
    ),
    // REQ-2259: each list filter, a link's included, is a reason a term is left out.
    ...termFilterNarrowings,
  ];
  // Until the terms read are those of the domains in view, the list is not yet the page's.
  const listPending = listLoading || termsScope !== listScope;
  const { ontology, setOntology, selectedId, setSelectedId, editing, setEditing, outOfList } =
    useGlossaryPanel(
      canEdit,
      {
        shown: listPending ? null : displayedTerms.map((term) => String(term.id)),
        leftOut: leftOutOf(
          t,
          readableTerms,
          (term) => String(term.id),
          (term) => term.name,
          termNarrowings,
        ),
      },
      terms,
    );

  const navigate = useNavigate();
  const [detail, setDetail] = useState<GlossaryTermDetail | null>(null);
  // REQ-1327: a term's edit, status changes and delete are offered only where the server would
  // accept them: glossary_rw AND the term's own curation rule (authorship, enterprise scope,
  // domain), which the detail reports. Duplicating is a create, so glossary_rw alone offers it.
  const canCurate = canEdit && detail !== null && detail.curatable;
  const [detailLoading, setDetailLoading] = useState(false);

  // REQ-2237: the ontology imports in place of the list, for a curator.
  const [imports, setImports] = useState(false);
  // REQ-2179: Find terms, and the review queue of what it proposes.
  // REQ-2277 rule 4: Find terms holds a multi-step task, so it has a deep link: `?findTerms=open`
  // is the dialog on its scan form and scans, `?findTerms=<scan id>` the review of that scan.
  const findTerms = useDialogParam("findTerms");
  const findTermsOpen = findTerms.value !== null;
  // REQ-2185 (amended 2026-12-24): a document's panel links a waiting term to its place there.
  const openDraft = searchParams.get(REVIEW_DRAFT_PARAM);
  // REQ-2115: the open term (its id is the page's `term`, useGlossaryPanel), once the glossary has
  // answered for it, and whether the Find terms dialog is open. Two domains may each hold a term of
  // one name (REQ-1591), so its domains tell it apart; its status and definition are what the panel
  // shows, for Polly to check a change it made against the term on screen.
  const shown = detail !== null && detail.id === selectedId ? detail : null;
  useScreenInputs("/context/ontology", {
    termName: shown?.name ?? null,
    termDomains: shown?.domains ?? null,
    termStatus: shown?.status ?? null,
    termDefinition: shown?.definition ?? null,
    findTerms: findTermsOpen,
  });

  const [actionError, setActionError] = useState("");
  // REQ-2277 (amended 2026-12-23): a related term clicked opens in the panel, with a way back to
  // the one before it. A term picked in the list starts afresh.
  const trail = useTermTrail(shown, setSelectedId);
  const { clear: clearTrail, follow } = trail;
  // Both leave the open term, so its form's unsaved changes are asked about first.
  const leave = usePanelLeave();
  const { guard } = leave;
  const navigateToTerm = useCallback(
    (termId: number) => guard(() => follow(termId)),
    [guard, follow],
  );
  const listPlace = useListPlace(selectedId !== null, termList.page);
  const pickTerm = (id: number | null) => {
    clearTrail();
    setSelectedId(id);
  };
  // The panel's close, and (REQ-2198) the end of a delete, the list already read again.
  const closePanel = () => {
    pickTerm(null);
    setDetail(null);
  };

  // REQ-1592: an expert is PICKED from the org's members, not typed. Naming an author decides who
  // may change the term from then on, so a typo would hand it to nobody.
  const [members, setMembers] = useState<AttributablePerson[]>([]);

  // The new-term form, open while it holds what the form starts from.
  const [newTerm, setNewTerm] = useState<NewTermSeed | null>(null);

  const refreshList = useCallback(async () => {
    // REQ-2277 (amended 2026-12-16): until the role's domains are answered the domains in view are
    // not known (a page hiding the system domains would read them all), so the list waits for them.
    if (domainsPending) return;
    setListLoading(true);
    try {
      // Every status is fetched: the search and the filters narrow the list in the browser.
      const domains = viewDomains && [...viewDomains];
      setTerms(await readTerms(domains));
      setTermsScope(JSON.stringify(domains));
    } finally {
      setListLoading(false);
    }
  }, [viewDomains, readTerms, domainsPending]);

  useEffect(() => {
    // Deferred so the loading flag is never set synchronously inside the effect body
    // (react-hooks/set-state-in-effect).
    const timer = window.setTimeout(() => void refreshList(), 100);
    return () => window.clearTimeout(timer);
  }, [refreshList]);

  // ``quiet``: read again in place (after a Save), so an open form keeps what it holds.
  // The open term's findings (REQ-2146), kept with the term they were read for.
  const [found, setFound] = useState<{ termId: number; findings: GlossaryFinding[] } | null>(null);
  const [retireOpen, setRetireOpen] = useState(false);
  const [deprecateOpen, setDeprecateOpen] = useState(false);
  const { unassignTag } = useUnassignTag();
  useEffect(() => {
    if (detail === null) return;
    let live = true;
    void fetchGlossaryFindings().then((rows) => {
      if (!live) return;
      // The findings list names only the terms that have any: a term it leaves out has none.
      const row = rows.find((r) => r.term_id === detail.id);
      setFound({ termId: detail.id, findings: row ? row.findings : [] });
    });
    return () => {
      live = false;
    };
  }, [detail]);
  const findings =
    found !== null && detail !== null && found.termId === detail.id ? found.findings : [];

  const loadDetail = useCallback(async (termId: number, quiet = false) => {
    if (!quiet) setDetailLoading(true);
    setActionError("");
    try {
      setDetail(await fetchGlossaryTerm(termId));
    } finally {
      if (!quiet) setDetailLoading(false);
    }
  }, []);

  // REQ-1845: Polly's glossary tools mutate terms entirely server-side (REST, never Apollo), so
  // this page — reported live as staying stale until a manual refresh — has no other way to learn
  // its list (and the currently-open term's detail, if any) is out of date.
  useEffect(() => {
    const handler = () => {
      void refreshList();
      if (selectedId !== null) void loadDetail(selectedId);
    };
    window.addEventListener("provisa:glossary-changed", handler);
    return () => window.removeEventListener("provisa:glossary-changed", handler);
  }, [refreshList, selectedId, loadDetail]);

  // The term is read when it opens, not again when another part of the address changes (which
  // gives setSelectedId a new identity): reading it again shows a loader in the panel's place, and
  // an open dialog of the panel's (Make an entity) closes with what was typed in it (REQ-2277).
  const dropSelected = useRef(setSelectedId);
  useLayoutEffect(() => {
    dropSelected.current = setSelectedId;
  });
  useEffect(() => {
    if (selectedId === null) return;
    // Deferred for the same set-state-in-effect rule as the list refresh above.
    const timer = window.setTimeout(
      () =>
        void loadDetail(selectedId).catch((e: unknown) => {
          // A remembered term since deleted is dropped: the panel falls back to the summary.
          if (!(e instanceof GlossaryTermGone)) throw e;
          dropSelected.current(null);
        }),
      0,
    );
    return () => window.clearTimeout(timer);
  }, [selectedId, loadDetail]);

  // REQ-1592: the org's members are the people a term can be attributed to. Loaded once for the
  // whole surface rather than per term — the roster does not change while the page is open — and
  // only for a curator, since a reader has no picker to fill. Read from the glossary's own roster,
  // under the right that fills the picker, not the team page's, which takes user management.
  useEffect(() => {
    if (!canEdit || !activeOrgId) return;
    listAttributablePeople()
      .then(setMembers)
      .catch((e: unknown) => setActionError(e instanceof Error ? e.message : String(e)));
  }, [canEdit, activeOrgId]);

  // Label the picker by the name a person would recognise, falling back through the identity the
  // server actually has: display name, then email, then the user id the term is keyed on.
  const memberOptions = useMemo(
    () =>
      members.map((m) => ({
        value: m.user_id,
        label: m.display_name || m.email || m.user_id,
      })),
    [members],
  );

  // REQ-1592: the enterprise scope is offered alongside the domains, to an org_glossary_rw holder
  // alone. It is exclusive — a term is either the whole org's or a named set of domains' — so
  // picking it clears the rest, and picking a domain clears it.
  const addDomainOptions = useMemo(
    () =>
      isOrgGlossaryOwner
        ? [
            { value: ENTERPRISE_DOMAIN, label: t("glossaryTab.enterpriseDomainLabel") },
            ...assignableDomainIds(filterDomains),
          ]
        : assignableDomainIds(filterDomains),
    [isOrgGlossaryOwner, filterDomains, t],
  );
  // Runs a mutation, then refreshes the detail panel and the list (names,
  // ref counts and deprecation flags all change server-side).
  const act = async (fn: () => Promise<void>, successMessage?: string) => {
    setActionError("");
    try {
      await fn();
      if (successMessage) notifications.show({ color: "green", message: successMessage });
      // The term and the list are read again together: neither waits on the other.
      await Promise.all([selectedId !== null ? loadDetail(selectedId) : null, refreshList()]);
    } catch (e) {
      setActionError(e instanceof Error ? e.message : String(e));
    }
  };

  // "+ New term" opens the form empty, whatever term is open or was duplicated and cancelled.
  const openNewTerm = () => setNewTerm({ name: "", definition: "", domains: [] });
  // REQ-2281 (amended 2026-12-24): a link names a term to create (NEW_TERM_PARAM): the same form,
  // its name filled in. The address keeps it until the form is closed.
  const linkedTerm = useDialogParam(NEW_TERM_PARAM);
  // Dropped through the page's own address writes: a created term opens right after, and an open
  // written before the address moved on would put the name back and the form with it.
  const { setParam: setAddressParam } = useDetailParam("ontology");
  const newTermSeed =
    newTerm ??
    (canEdit && linkedTerm.value !== null
      ? { name: linkedTerm.value, definition: "", domains: [] }
      : null);
  const closeNewTerm = () => {
    setNewTerm(null);
    setAddressParam(NEW_TERM_PARAM, null);
  };
  // Duplicate, from a term's panel: the same form filled with the term's definition and domains
  // under "<name>-copy" (editable; a name that exists is refused on save by the create). Not
  // copied: its links (columns, tables, relationships) and its reviews.
  const openDuplicateTerm = (term: GlossaryTermDetail) =>
    setNewTerm({
      name: `${term.name}-copy`,
      definition: term.definition ?? "",
      domains: [...term.domains],
    });

  // Resolves once the term is deleted and the list read again; rejects with the server's reason.
  const deleteTerm = async (term: GlossaryTermDetail) => {
    await deleteGlossaryTerm(term.id);
    notifications.show({
      color: "green",
      message: t("glossaryTab.deleted", { name: term.name }),
    });
    await refreshList();
  };

  const bulk = useGlossaryBulkGenerate({
    domains: viewDomains,
    setError: setActionError,
    setReview,
    afterRun: async () => {
      if (selectedId !== null) await loadDetail(selectedId);
      await refreshList();
    },
  });

  // After the form's Save. Moving a term's last column away is the retire path: the server settles
  // the term and usually removes it, so the selection is cleared rather than re-read (a bare 404).
  // A refused change leaves the form open, the term read again under it.
  const handleSaved = async (done: boolean, removed: boolean) => {
    if (removed) {
      setSelectedId(null);
      setDetail(null);
      setEditing(false);
    }
    // The term (unless removed) and the list are read again together.
    await Promise.all([
      !removed && selectedId !== null ? loadDetail(selectedId, true) : null,
      refreshList(),
    ]);
    if (done) {
      setEditing(false);
      notifications.show({ color: "green", message: t("glossaryTab.updated") });
    }
  };

  // Kept from render to render: the term graph (REQ-2150) is drawn again only when its words change.
  const relTypeOptions = useMemo(
    // REQ-1387: the grounding types first, RELATED_TO last.
    () =>
      orderRelTypes(GLOSSARY_REL_TYPES).map((rt) => ({
        value: rt,
        label: t(`glossaryTab.rel_${rt}`),
      })),
    [t],
  );
  const kindOptions = GLOSSARY_EXPERT_KINDS.map((k) => ({
    value: k,
    label: t(`glossaryTab.kind_${k}`),
  }));
  // REQ-1590: a reader sees the same sentence a curator does, without the picker that changes it.
  const relLabel = useCallback(
    (options: { value: string; label: string }[], relType: string) =>
      options.find((o) => o.value === relType)?.label ?? relType,
    [],
  );
  const detailId = detail?.id;
  const otherTermOptions = useMemo(
    () => termOptions(terms.filter((term) => term.id !== detailId)),
    [terms, detailId],
  );
  // REQ-2141 (amended 2026-12-07): the class terms, which an identifier column may move to.
  const classTermIds = useMemo(
    () => new Set(terms.filter((term) => termRole(term) === "class").map((x) => x.id)),
    [terms],
  );
  // The open term's row, or once read the term itself: it names the panel while it is read.
  const opened =
    selectedId === null ? undefined : (shown ?? terms.find((term) => term.id === selectedId));
  // Beside an open term the list is its names alone (REQ-2277, amended 2026-12-23).
  const namesOnly = selectedId !== null;
  const listColumns = namesOnly ? 1 : termColumns.length;
  // The terms the viewer may read that a filter, the search or the domains in view leave out: what
  // an empty list's button brings back.
  const narrowedOut =
    displayedTerms.length > 0 || readableTerms === null
      ? []
      : readableTerms.filter((term) => termNarrowings.some((n) => n !== null && n.hides(term)));

  return (
    <>
      {/* The standard page header: the filter and the commands, which move into the (...) menu when
          the header is too narrow for them (PageActions). No page title (REQ-2277, amended
          2026-12-24): the page's (?) help is at the foot of the section's list. */}
      <div className="page-header">
        {/* REQ-2277: the pills choose the status and To review (amended 2026-12-24) and sit on
            the filter's line (amended 2026-12-22), shown with the term list only. */}
        <FilterLine
          filter={
            <FilterInput
              value={query}
              onChange={setQuery}
              placeholder={t("glossaryTab.searchPlaceholder")}
              testId="glossary-search"
              remember={false}
            />
          }
          counts={
            !(imports && canEdit) &&
            !ontology && (
              // REQ-2277 (amended 2026-12-20, A LIST'S STATUS COUNTS): the terms under the search
              // and every filter but the status. A pill is where a status is chosen, one at a time
              // (amended 2026-12-24); a link or a choice kept from before may name several.
              <CountStrip
                items={searchedTerms.filter((term) =>
                  matchesTermFilters(term, { ...filters, status: [] }),
                )}
                status={{
                  of: (term) => term.status,
                  values: TERM_STATUSES.map((st) => ({
                    value: st,
                    label: t(`glossaryTab.status_${st}`),
                    color: STATUS_COLOUR[st],
                  })),
                  active: filters.status,
                  onSelect: (status) => setStatusFilter(status ? [status as TermStatus] : []),
                }}
                flag={{
                  name: "to-review",
                  label: t("glossaryTab.toReview"),
                  count: searchedTerms.filter((term) =>
                    matchesTermFilters(term, { ...filters, toReview: true }),
                  ).length,
                  on: filters.toReview,
                  onChange: setToReviewOnly,
                }}
                testId="glossary-counts"
              />
            )
          }
        />
        <PageActions>
          {canEdit && (
            <PageCommand
              description={t("pageCommands.addTerm")}
              docs="ontology/#building-a-glossary-that-grounds"
            >
              <CreateButton
                label={t("glossaryTab.newTerm")}
                onClick={openNewTerm}
                data-testid="glossary-new-btn"
              />
            </PageCommand>
          )}
          <PageCommand
            description={t("pageCommands.ontologyView")}
            docs="ontology/#working-with-the-ontology"
          >
            <OntologyToggle
              open={ontology && !imports}
              onChange={(open) => {
                setImports(false);
                setOntology(open);
              }}
            />
          </PageCommand>
          {canEdit && (
            <PageCommand
              description={t("pageCommands.ontologyImports")}
              docs="ontology/#working-with-the-ontology"
            >
              <ImportsToggle open={imports} onChange={setImports} />
            </PageCommand>
          )}
          {canEdit ? (
            // The AI drafts, both behind one sparkle: relationships between the terms, and the
            // definitions the terms lack.
            <PageCommand
              description={t("pageCommands.ontologyGenerate")}
              docs="ontology/#finding-terms-in-documents-and-tables"
            >
              <Menu position="bottom-end" withinPortal transitionProps={{ duration: 0 }}>
                <Menu.Target>
                  <ActionIcon
                    size="input-sm"
                    variant="subtle"
                    loading={bulk.generating}
                    aria-label={t("glossaryTab.generateMenu")}
                    data-testid="glossary-generate-menu"
                  >
                    <Sparkles size={16} aria-hidden />
                  </ActionIcon>
                </Menu.Target>
                <Menu.Dropdown>
                  <Menu.Item onClick={() => findTerms.open()} data-testid="glossary-find-terms-btn">
                    {t("findTerms.menuItem")}
                  </Menu.Item>
                  <Menu.Item
                    data-changes="true"
                    onClick={() => void bulk.generateRelationships()}
                    data-testid="glossary-bulk-relationships-btn"
                  >
                    {t("glossaryTab.bulkGenerateRelationships")}
                  </Menu.Item>
                  <Menu.Item
                    data-changes="true"
                    onClick={() => void bulk.generateDefinitions()}
                    data-testid="glossary-bulk-definitions-btn"
                  >
                    {t("glossaryTab.bulkGenerateDefinitions")}
                  </Menu.Item>
                </Menu.Dropdown>
              </Menu>
            </PageCommand>
          ) : (
            // REQ-1590: say which of the two rights the viewer holds, so a reader who expected to
            // curate knows a right is missing rather than that the buttons failed to render.
            <PageCommand
              description={t("glossaryTab.readOnlyHint")}
              docs="ontology/#working-with-the-ontology"
            >
              <Badge variant="light" color="gray" data-testid="glossary-read-only">
                {t("glossaryTab.readOnly")}
              </Badge>
            </PageCommand>
          )}
        </PageActions>
      </div>

      <GraphFavorite
        onOntology={(search) => {
          setImports(false);
          setOntology(true);
          setQuery(search);
        }}
      />
      {/* REQ-2130: the Ontology View in place of the list, read and drawn once it is opened. */}
      {imports && canEdit ? (
        <OntologyImportsView
          terms={terms}
          domainOptions={addDomainOptions}
          domainsEnabled={domainsEnabled}
          defaultDomains={defaultFindDomains(viewDomains, addDomainOptions)}
        />
      ) : ontology ? (
        <OntologyView search={query} onSearch={setQueryState} />
      ) : (
        <>
          {/* REQ-2277 (amended 2026-12-23): the filters on one line above the list and its panel. */}
          <TermFilterControls
            filters={filters}
            onGrounding={setGroundingFilter}
            onAgentVisible={setAgentVisibleOnly}
            onRelatedTo={setRelatedToOnly}
          />
          {/* With no term open there is no panel to say it in. */}
          {actionError && selectedId === null && (
            <Alert color="red" mb="xs" data-testid="glossary-error">
              {actionError}
            </Alert>
          )}
          <SplitPane
            outOfList={outOfList}
            leave={leave}
            testId="glossary-panel"
            storageKey="provisa.ontology.detailWidth"
            title={opened?.name}
            onClose={closePanel}
            // Escape closes a term that is only being read; it never drops what is typed.
            closeOnEscape={!editing}
            labels={{
              panel: t("glossaryTab.detailPanel"),
              resize: t("tablesPage.resizeDetail"),
              expand: t("tablesPage.expandDetail"),
              restore: t("tablesPage.restoreDetail"),
              close: t("tablesPage.closeDetail"),
              backToList: t("tablesPage.backToList"),
            }}
            list={
              listPending && displayedTerms.length === 0 ? (
                <Group justify="center" py="md" data-testid="glossary-list-loading">
                  <Loader size="xs" />
                </Group>
              ) : (
                <>
                  <ListTable testId="glossary-list">
                    <ListHead
                      sortGroup={termList}
                      // Beside Polly in a narrow window the definition, already cut short, gives way first.
                      columns={
                        namesOnly
                          ? [{ col: "name" }]
                          : [
                              { col: "name" },
                              { col: "definition", cap: DEFINITION_CAP_PX, hide: 1 },
                              { col: "status" },
                              { col: "grounded" },
                              { col: "relationships", width: "1%", hide: 2 },
                            ]
                      }
                    />
                    <Table.Tbody>
                      {displayedTerms.length === 0 && (
                        <ListEmpty colSpan={listColumns} testId="glossary-empty">
                          {narrowedOut.length > 0 ? (
                            <EmptyState
                              message={t("glossaryTab.noMatch")}
                              action={undoNarrowingAction(t, narrowedOut, termNarrowings)}
                              testId="glossary-empty-state"
                            />
                          ) : canEdit ? (
                            <EmptyState
                              message={t("glossaryTab.empty")}
                              action={{
                                label: t("glossaryTab.newTermTitle"),
                                onClick: openNewTerm,
                              }}
                              testId="glossary-empty-state"
                            />
                          ) : (
                            <EmptyState
                              message={t("glossaryTab.empty")}
                              readOnlyReason={t("glossaryTab.emptyReadOnly")}
                              testId="glossary-empty-state"
                            />
                          )}
                        </ListEmpty>
                      )}
                      {/* A row opens its term in the panel, swaps it, or closes it. */}
                      <ListItems
                        state={termList}
                        colSpan={listColumns}
                        rowKey={(term) => term.id}
                        render={(term) => (
                          <TermRow
                            term={term}
                            label={termLabel(term, terms)}
                            namesOnly={namesOnly}
                            selected={term.id === selectedId}
                            onClickCapture={listPlace.keep}
                            onClick={() =>
                              term.id === selectedId ? closePanel() : pickTerm(term.id)
                            }
                          />
                        )}
                      />
                    </Table.Tbody>
                  </ListTable>
                  <ListPager state={termList} />
                </>
              )
            }
          >
            {selectedId === null ? null : (
              // REQ-2010: the term the detail shows, for a demo tour's step to anchor on.
              <div data-testid="glossary-detail" data-glossary-open={shown?.name}>
                {trail.before !== null && (
                  <Button
                    variant="subtle"
                    size="compact-sm"
                    mb="xs"
                    leftSection={<ArrowLeft size={14} />}
                    onClick={() => guard(trail.back)}
                    data-testid="glossary-back-to-term"
                  >
                    {t("glossaryTab.backToTerm", { name: trail.before.name })}
                  </Button>
                )}
                {detailLoading || detail === null || detail.id !== selectedId ? (
                  <Group justify="center" py="md">
                    <Loader size="xs" />
                  </Group>
                ) : (
                  <TermHeadActions
                    detail={detail}
                    canEdit={canEdit}
                    canCurate={canCurate}
                    act={act}
                    onEdit={() => setEditing(true)}
                    onDuplicate={() => openDuplicateTerm(detail)}
                    onApprove={() => setApproveOpen(true)}
                    onDeprecate={() => setDeprecateOpen(true)}
                    onRetire={() => setRetireOpen(true)}
                    onDelete={() => deleteTerm(detail)}
                    onTagsChanged={() => void loadDetail(detail.id, true)}
                    editing={editing}
                  >
                    {actionError && (
                      <Alert color="red" data-testid="glossary-error">
                        {actionError}
                      </Alert>
                    )}

                    {/* A draft's and a term's grounding's state hints sit beside their values
                    (TermReadView): Status, Grounding. */}
                    {/* REQ-1387 (RELATED_TO IS THE LAST RESORT): held only by RELATED_TO, which does
                    not ground, so the pair may want a term between. Guidance, never a block. */}
                    {onlyRelatedTo(detail) && <RelatedToHint />}

                    <TermDetailTabs entity={editing ? null : detail.entity}>
                      {!editing && (
                        <TermToReview
                          findings={findings}
                          fixesOf={(f): FindingFix[] => {
                            const edit: FindingFix = {
                              label: t("glossaryTab.edit"),
                              run: () => setEditing(true),
                              testId: "glossary-finding-fix-edit",
                            };
                            switch (f.kind) {
                              case "unlinked_tables":
                                // REQ-2141: one fix per relationship that joins the tables as
                                // the same entity, existing or to declare (Relationships page).
                                return unlinkedTablesFixes(f.params, navigate, t);
                              case "tag_wrong_kind":
                                return canCurate
                                  ? f.params.tags.split(", ").map((tag) => ({
                                      label: t("glossaryTab.findingUnmark", { tag }),
                                      run: () =>
                                        void act(async () => {
                                          const r = await unassignTag({
                                            tagId: tag,
                                            objectType: "term",
                                            termId: detail.id,
                                          });
                                          if (!r.success) throw refusalError(r);
                                        }),
                                      testId: `glossary-finding-fix-unmark-${tag}`,
                                    }))
                                  : [];
                              case "retirement_blocked":
                                return canCurate
                                  ? [
                                      {
                                        label: t("glossaryTab.findingFix_retirement_blocked"),
                                        run: () => setRetireOpen(true),
                                        testId: "glossary-finding-fix-retire",
                                      },
                                    ]
                                  : [];
                              case "path_pending":
                                // REQ-1387: open each term whose approval grounds this one.
                                return (
                                  f.params.approve ? f.params.approve.split(", ") : []
                                ).flatMap((name) => {
                                  const term = terms.find((x) => x.name === name);
                                  return term
                                    ? [
                                        {
                                          label: t("glossaryTab.findingFix_path_pending", {
                                            term: name,
                                          }),
                                          run: () => navigateToTerm(term.id),
                                          testId: `glossary-finding-fix-open-${term.id}`,
                                        },
                                      ]
                                    : [];
                                });
                              case "antonym_value": // REQ-2385
                              case "orphaned_value_ref":
                                return canCurate ? [valueFindingFix(f, detail.id, act, t)] : [];
                              case "class_and_attribute":
                              case "no_data":
                              case "approved_not_grounded":
                                return canCurate ? [edit] : [];
                            }
                          }}
                        />
                      )}

                      {editing ? (
                        <TermEditForm
                          term={detail}
                          otherTermOptions={otherTermOptions}
                          classTermIds={classTermIds}
                          relTypeOptions={relTypeOptions}
                          kindOptions={kindOptions}
                          memberOptions={memberOptions}
                          domainOptions={addDomainOptions.map((o) =>
                            typeof o === "string" ? { value: o, label: o } : o,
                          )}
                          domainsEnabled={domainsEnabled}
                          relLabel={relLabel}
                          navigateToTerm={navigateToTerm}
                          onSaved={handleSaved}
                          onCancel={() => setEditing(false)}
                          onTermCreated={() => void refreshList()}
                        />
                      ) : (
                        <TermReadView
                          term={detail}
                          relTypeOptions={relTypeOptions}
                          otherTermOptions={otherTermOptions}
                          relLabel={relLabel}
                          navigateToTerm={navigateToTerm}
                          canEdit={canCurate}
                          onTagsChanged={() => void loadDetail(detail.id, true)}
                          onEdgesChanged={() => void loadDetail(detail.id, true)}
                        />
                      )}
                    </TermDetailTabs>
                  </TermHeadActions>
                )}
              </div>
            )}
          </SplitPane>
        </>
      )}

      {newTermSeed !== null && (
        <NewTermDialog
          from={newTermSeed}
          domainOptions={addDomainOptions}
          domainsEnabled={domainsEnabled}
          onClose={closeNewTerm}
          onCreated={async (id) => {
            closeNewTerm();
            await refreshList();
            setSelectedId(id);
          }}
        />
      )}

      {findTermsOpen && (
        <FindTermsDialog
          terms={terms}
          domainOptions={addDomainOptions}
          domainsEnabled={domainsEnabled}
          defaultDomains={defaultFindDomains(viewDomains, addDomainOptions)}
          openScan={findTerms.value === OPEN ? null : Number(findTerms.value)}
          onOpenScan={(scanId) => findTerms.replace(scanId === null ? OPEN : String(scanId))}
          openDraft={openDraft === null ? null : Number(openDraft)}
          onClose={() => findTerms.close([REVIEW_DRAFT_PARAM])}
          onGlossaryChanged={() => void refreshList()}
        />
      )}
      {detail && deprecateOpen && (
        <DeprecateTermDialog
          term={detail}
          onClose={() => setDeprecateOpen(false)}
          onDeprecated={() => {
            setDeprecateOpen(false);
            // Deprecated already: the term and the list are read again, and the reader told.
            void act(async () => undefined, t("glossaryTab.deprecateDone"));
          }}
        />
      )}
      {detail && retireOpen && (
        <RetireTermDialog
          term={detail}
          terms={terms}
          onClose={() => setRetireOpen(false)}
          onRetired={() => {
            setRetireOpen(false);
            // Retired already: the term and the list are read again, and the reader told.
            void act(async () => undefined, t("glossaryTab.retireDone"));
          }}
        />
      )}
      {detail && approveOpen && (
        <ModalLayout
          opened
          onClose={() => setApproveOpen(false)}
          title={t("glossaryTab.impactTitle_approve", { term: detail.name })}
          data-testid="glossary-approve-dialog"
        >
          <Stack gap="sm">
            <TermImpactPreview termId={detail.id} action="approve" />
            <FormFooter
              onCancel={() => setApproveOpen(false)}
              action={
                <Button
                  data-changes="true"
                  color="teal"
                  leftSection={<BadgeCheck size={14} />}
                  onClick={() => {
                    setApproveOpen(false);
                    void act(() => approveGlossaryTerm(detail.id), t("glossaryTab.approveDone"));
                  }}
                  data-testid="glossary-approve-confirm"
                >
                  {t("glossaryTab.approve")}
                </Button>
              }
            />
          </Stack>
        </ModalLayout>
      )}
      <RelatedToReviewModal
        review={review}
        onClose={() => setReview([])}
        onShowTerm={(termId) => {
          setReview([]);
          navigateToTerm(termId);
        }}
      />
    </>
  );
}
