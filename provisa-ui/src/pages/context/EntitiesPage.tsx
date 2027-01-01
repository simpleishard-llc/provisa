// Copyright (c) 2026 Kenneth Stott
// Canary: 65bcfd42-4b17-426d-ba45-2c9f98473cb5
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Navigate, useLocation, useSearchParams } from "react-router-dom";
import type { TFunction } from "i18next";
import { Alert, Code, Group, Stack, Table, Tabs, Text } from "@mantine/core";
import { Plus } from "lucide-react";
import { commaSeparated, entityName } from "../../components/entityName";
import { PageLoading } from "../../components/PageLoading";
import {
  fetchEntities,
  fetchEntity,
  type EntityDetail,
  type EntitySource,
  type EntitySummary,
} from "../../api/entities";
import { FoundNamesReview } from "./FoundNamesReview";
import { TextScanLine, TextScanSettingsForm } from "./EntityTextScan";
import { CreateButton } from "../../components/CreateButton";
import { PageActions } from "../../components/PageActions";
import { PageCommand } from "../../components/PageCommand";
import { EmptyState } from "../../components/list/EmptyState";
import { undoNarrowingAction } from "../../components/list/emptyStateAction";
import { FilterInput } from "../../components/admin/FilterInput";
import { ListRow } from "../../components/list/ListTable";
import { SortGroupTable } from "../../components/list/SortGroupTable";
import { PanelBody } from "../../components/list/PanelBody";
import { SplitPane } from "../../components/list/SplitPane";
import { namedIn, useRememberedDetail } from "../../components/list/useDetailParam";
import { ErdToggle } from "../../components/erd/ErdToggle";
import { ErdView } from "../../components/erd/ErdView";
import { ErdEntityFocusActions } from "../../components/erd/ErdFocusActions";
import { focusOnEntity } from "../../components/erd/erd-focus";
import { useErdView } from "../../components/erd/useErdView";
import { mapTabHref } from "./mapTabLink";
import { useScreenInputs } from "../../mcp/screenState";
import {
  detailListOf,
  domainNarrowing,
  searchNarrowing,
  shownBy,
} from "../../components/list/leftOut";
import { WHOLE_ORG } from "../../components/admin/referenceScope";
import { useDomainFilter } from "../../context/DomainFilterContext";
import { useViewDomains } from "../../lib/viewDomains";
import { notifySuccess } from "../../lib/notifySuccess";
import { useUrlFilter, useUrlTab } from "../../components/list/useUrlFilter";
import { EntityAliasReview } from "./EntityAliasReview";
import { EntityEditForm } from "./EntityEditForm";
import { EntityPanel, ScanStatus } from "./EntityPanel";
import { GoldenRecordsSection } from "./GoldenRecordsSection";
import { NewEntityPanel } from "./NewEntityPanel";

/** REQ-2281 (amended 2026-12-01): the Entities page's tabs. REQ-2459: the page's diagram is the ERD in
 * its Entities view, in the list's place, and no tab of its own. Rule 11 (amended 2026-12-03): the Relationship
 * types and Review tabs are retired. Rule 12: the review of alias suggestions. REQ-2282: the names
 * found in text. */
const ENTITY_TABS = ["entities", "aliases", "names", "settings"] as const;
type EntityTab = (typeof ENTITY_TABS)[number];

/** The domains feeding an entity, each once, in name order. */
function feedingDomains(sources: EntitySource[]): string[] {
  return [...new Set(sources.map((s) => s.domain_id))].sort();
}

/** What feeds an entity: its domains, and the names found in text where they are a source of it. */
const feedingText = (t: TFunction, e: EntitySummary): string =>
  [
    ...feedingDomains(e.sources),
    ...(e.text_type === null ? [] : [t("entitiesPage.textSource")]),
  ].join(", ");

/** What an entity's feeding cell says of its tables: how many it reads, where it reads any. */
function tableCountText(t: TFunction, e: EntitySummary): string {
  if (e.sources.length === 0) return "";
  return ` (${t("entitiesPage.tableCount", { count: new Set(e.sources.map((s) => s.table_id)).size })})`;
}

/** Every text an entity's row shows: what the page's filter finds the row by. */
function rowTexts(t: TFunction, e: EntitySummary): (string | null)[] {
  return [
    e.name,
    e.definition,
    e.owner,
    feedingText(t, e),
    ...e.sources.map((s) => s.table_name),
    tableCountText(t, e),
    e.hidden_sources > 0 ? t("entitiesPage.hiddenSources", { count: e.hidden_sources }) : null,
    t(`entitiesPage.scan.${e.scan.state}`),
    e.scan.refreshed_at,
    e.scan.error,
  ];
}

/**
 * REQ-2281: Context > Entities. Amended 2026-12-03, its tabs: Entities (the list, and a
 * deep-linked panel, ?entity=<name>, with the entity's term, groundings and roles, canonical
 * setting, normalization, aliases, exclusions, references and its edges, read only), Alias review (rule 12: the names that may be other
 * names of an entity) and Settings (text scanning). The tab is in the URL (?tab=). Amended
 * 2026-12-24: + Entity, shown to the people Make an entity is shown to on a term, asks in the
 * detail panel for the term (NewEntityPanel), then opens that same form. Amended 2026-12-04: no domain filter of its own -- the navbar Domains filter
 * narrows the list and the map to the entities whose class term is in a selected domain, and
 * clearing it shows every entity the role reads.
 */
export function EntitiesPage() {
  const [params] = useSearchParams();
  const moved = mapTabHref(params);
  return moved === null ? <EntitiesTabs /> : <Navigate to={moved} replace />;
}

function EntitiesTabs() {
  const { t } = useTranslation();
  const erd = useErdView();
  const chosen = namedIn("entities", useLocation().search);
  const [tab, setTab] = useUrlTab<EntityTab>("tab", ENTITY_TABS);
  const [search, setSearch] = useUrlFilter();
  const [state, setState] = useState<EntityList | null>(null);
  // What the panel holds in place of an entity's detail: the form making one, or editing it.
  const [form, setForm] = useState<EntityForm>(null);
  // No page title (maintainer 2026-12-15): the header is the entities' filter, on their tab only.
  const header = tab === "entities" && (
    <div className="page-header">
      <FilterInput
        value={search}
        onChange={setSearch}
        placeholder={t("entitiesPage.filterPlaceholder")}
        testId="entities-filter"
      />
      <PageActions>
        {/* Hidden while a form is open in the panel (it ends in Save, Cancel). */}
        {state?.can_create && form === null && (
          <PageCommand description={t("pageCommands.addEntity")} docs="ontology/#entity-settings">
            <CreateButton
              label={t("entitiesPage.panelLabel")}
              onClick={() => setForm("new")}
              data-testid="entities-add"
            />
          </PageCommand>
        )}
        <PageCommand description={t("entitiesPage.erdHelp")} docs="ontology/#entity-map">
          <ErdToggle
            page="entities"
            label={t("entitiesPage.viewErd")}
            // REQ-2459: narrowed to the entity chosen, where one is.
            focusing={chosen === null ? undefined : focusOnEntity(chosen)}
          />
        </PageCommand>
      </PageActions>
    </div>
  );
  // Polly's read_screen reads the page's view from here; what the diagram shows, from ErdView.
  useScreenInputs("/context/entities", {
    tab,
    view: erd.on ? "erd" : "list",
    entity: chosen,
    entities: erd.focus.entities,
  });
  return (
    <div className="page page-sticky-head" data-testid="entities-page">
      {header}
      <Tabs
        value={tab}
        onChange={(v) => {
          if (!v) return;
          setForm(null);
          setTab(v as EntityTab);
        }}
      >
        <Tabs.List aria-label={t("entitiesPage.tabs")} data-testid="entities-tabs">
          {ENTITY_TABS.map((v) => (
            <Tabs.Tab key={v} value={v} data-testid={`entities-tab-${v}`}>
              {t(`entitiesPage.tab.${v}`)}
            </Tabs.Tab>
          ))}
        </Tabs.List>
      </Tabs>
      {tab === "entities" && (
        <EntitiesTab
          search={search}
          setSearch={setSearch}
          state={state}
          setState={setState}
          form={form}
          setForm={setForm}
        />
      )}
      {tab === "aliases" && <EntityAliasReview />}
      {tab === "names" && <FoundNamesReview onSettings={() => setTab("settings")} />}
      {tab === "settings" && (
        // The setting takes its natural height and the page scrolls (.page-aux), as an open
        // form does: inside the sticky-head page it was clipped past the window's bottom.
        <Stack gap="md" mt="md" className="page-aux" data-testid="entities-settings">
          <TextScanLine />
          <TextScanSettingsForm />
        </Stack>
      )}
    </div>
  );
}

interface EntityList {
  can_create: boolean;
  entities: EntitySummary[];
}
type EntityForm = "new" | "edit" | null;

function EntitiesTab({
  search,
  setSearch,
  state,
  setState,
  form,
  setForm,
}: {
  search: string;
  setSearch: (v: string) => void;
  state: EntityList | null;
  setState: (list: EntityList) => void;
  form: EntityForm;
  setForm: (form: EntityForm) => void;
}) {
  const { t } = useTranslation();
  const [error, setError] = useState("");
  // The new entity's panel head: the term picked, once one is.
  const [picked, setPicked] = useState<string | null>(null);
  const within = useViewDomains();
  const erd = useErdView();
  const { ensureDomainChecked } = useDomainFilter();
  const narrowings = [
    // An entity is in its class term's domains; a whole-org term's entity is in every domain.
    domainNarrowing<EntitySummary>(t, within, ensureDomainChecked, (e) =>
      e.domains.includes(WHOLE_ORG) ? [] : e.domains,
    ),
    searchNarrowing<EntitySummary>(
      t,
      search,
      () => setSearch(""),
      (e) => rowTexts(t, e),
    ),
  ];
  const detail = useRememberedDetail(
    "entities",
    detailListOf(
      t,
      state === null ? null : state.entities,
      (e) => e.name,
      (e) => e.name,
      narrowings,
    ),
  );
  const section = detail.tab as string; // the entities' panel has tabs, so one is always shown
  const record = useSearchParams()[0].get("record");
  // The detail last read; shown only while it is the entity the URL names.
  const [fetched, setFetched] = useState<EntityDetail | null>(null);
  const open = fetched !== null && fetched.name === detail.id ? fetched : null;
  // The server's refusal of the detail last read (an entity whose stored aliases the store
  // refuses), shown in the panel while it is the entity the URL names.
  const [refused, setRefused] = useState<{ name: string; message: string } | null>(null);
  const refusal = refused !== null && refused.name === detail.id ? refused.message : null;

  const load = useCallback(
    () =>
      fetchEntities()
        .then(setState)
        .catch((e) => setError(String(e))),
    [setState],
  );
  const loadDetail = (name: string) =>
    fetchEntity(name)
      .then((d) => {
        setRefused(null);
        setFetched(d);
      })
      .catch((e) => setRefused({ name, message: e instanceof Error ? e.message : String(e) }));

  useEffect(() => {
    void load();
  }, [load]);
  useEffect(() => {
    if (detail.id !== null) void loadDetail(detail.id);
  }, [detail.id]);
  const closeForm = useCallback(() => {
    setForm(null);
    setPicked(null);
  }, [setForm]);
  // One thing in the panel at a time. + Entity closes the entity open; one the address names from
  // then on (a refused term's link, Back) takes the panel from the form.
  const { id: openId, close } = detail;
  const starting = useRef<"no" | "closing" | "open">("no");
  useEffect(() => {
    if (form !== "new") {
      starting.current = "no";
    } else if (openId === null) {
      starting.current = "open";
    } else if (starting.current === "no") {
      starting.current = "closing";
      close();
    } else if (starting.current === "open") {
      closeForm();
    }
  }, [form, openId, close, closeForm]);

  if (error && !state) return <Alert color="red">{error}</Alert>;
  if (!state) return <PageLoading message={t("entitiesPage.loading")} />;

  const shown = shownBy(state.entities, narrowings);
  const panelTitle =
    form === "new"
      ? picked === null
        ? t("entitiesPage.newTitle")
        : t("termEntity.makeTitle", { name: picked })
      : open !== null
        ? open.name
        : refusal !== null
          ? (detail.id ?? "")
          : "";
  const panelBody =
    form === "new" ? (
      <NewEntityPanel
        onPicked={setPicked}
        onCancel={closeForm}
        onMade={async (name) => {
          // Read again first: the panel opens only an entity the list holds.
          await load();
          closeForm();
          detail.open(name);
        }}
      />
    ) : open !== null && form === "edit" ? (
      <EntityEditForm
        entity={open}
        onCancel={closeForm}
        onSaved={async (requested) => {
          closeForm();
          notifySuccess(
            requested > 0
              ? t("entitiesPage.savedRequested", { count: requested })
              : t("entitiesPage.saved"),
          );
          await loadDetail(open.name);
          await load();
        }}
      />
    ) : open !== null ? (
      <PanelBody>
        <ErdEntityFocusActions name={open.name} />
        <EntityPanel
          entity={open}
          tab={section}
          onTab={detail.setTab}
          record={record}
          onRecord={(key) => detail.setParam("record", key)}
          onEdit={() => setForm("edit")}
          onChanged={() => loadDetail(open.name)}
        />
        {/* A record open says itself which domains adopted it, and offers adoption. */}
        {(section !== "records" || record === null) && (
          <GoldenRecordsSection key={open.name} entity={open} />
        )}
      </PanelBody>
    ) : refusal !== null ? (
      <Alert color="red" data-testid={`entity-detail-error-${detail.id}`}>
        {refusal}
      </Alert>
    ) : null;

  return (
    <>
      {error && <Alert color="red">{error}</Alert>}
      <SplitPane
        outOfList={detail.outOfList}
        testId="entities-split"
        storageKey="provisa.entities.detailWidth"
        title={panelTitle}
        onClose={() => {
          closeForm();
          detail.close();
        }}
        closeOnEscape={form === null}
        labels={{
          panel: t("entitiesPage.panelLabel"),
          resize: t("tablesPage.resizeDetail"),
          expand: t("tablesPage.expandDetail"),
          restore: t("tablesPage.restoreDetail"),
          close: t("tablesPage.closeDetail"),
          backToList: t("tablesPage.backToList"),
        }}
        list={
          erd.on ? (
            <ErdView
              page="entities"
              search={search}
              selected={detail.id}
              onOpen={(name) => {
                closeForm();
                // REQ-2459 (amended 2026-12-24): an entity chosen opens on its Records tab.
                detail.open(name, { tab: "records" });
              }}
            />
          ) : (
            <SortGroupTable
              testPrefix="entities"
              testId="entities-table"
              rows={shown}
              columns={[
                { key: "name", label: t("entitiesPage.columnName"), sortValue: (e) => e.name },
                {
                  key: "description",
                  label: t("entitiesPage.columnDescription"),
                  sortValue: (e) => e.definition ?? "",
                },
                {
                  key: "owner",
                  label: t("entitiesPage.columnOwner"),
                  sortValue: (e) => e.owner ?? "",
                },
                {
                  key: "feeding",
                  label: t("entitiesPage.columnFeeding"),
                  sortValue: (e) => e.sources.length + e.hidden_sources,
                },
                {
                  key: "scan",
                  label: t("entitiesPage.columnScan"),
                  sortValue: (e) => e.scan.refreshed_at ?? "",
                },
              ]}
              headers={[
                { col: "name" },
                { col: "description" },
                { col: "owner" },
                { col: "feeding" },
                { col: "scan" },
              ]}
              colSpan={5}
              rowKey={(e) => e.name}
              empty={
                // Not while the form making the first entity is open beside it: its button would
                // start that form over.
                shown.length > 0 ? undefined : state.entities.length > 0 ? (
                  <EmptyState
                    message={t("entitiesPage.noMatch")}
                    action={undoNarrowingAction(t, state.entities, narrowings)}
                    testId="entities-empty-state"
                  />
                ) : form === "new" ? undefined : state.can_create ? (
                  <EmptyState
                    message={t("entitiesPage.empty")}
                    action={{
                      label: (
                        <Group gap={6} wrap="nowrap">
                          <Plus size={14} />
                          {t("entitiesPage.panelLabel")}
                        </Group>
                      ),
                      onClick: () => setForm("new"),
                    }}
                    testId="entities-empty-state"
                  />
                ) : (
                  <EmptyState
                    message={t("entitiesPage.empty")}
                    readOnlyReason={t("entitiesPage.emptyReadOnly")}
                    testId="entities-empty-state"
                  />
                )
              }
              emptyTestId="entities-empty"
              render={(e) => (
                <ListRow
                  key={e.name}
                  testId={`entity-row-${e.name}`}
                  selected={e.name === detail.id}
                  onClick={() => {
                    closeForm();
                    if (detail.id === e.name) detail.close();
                    else detail.open(e.name);
                  }}
                >
                  <Table.Td>
                    <Code>{e.name}</Code>
                  </Table.Td>
                  <Table.Td>{e.definition ?? ""}</Table.Td>
                  <Table.Td>{e.owner ?? ""}</Table.Td>
                  <Table.Td>
                    <Text fz="sm">
                      {commaSeparated([
                        ...feedingDomains(e.sources).map((d) => entityName("domain", d)),
                        ...(e.text_type === null ? [] : [t("entitiesPage.textSource")]),
                      ])}
                      {tableCountText(t, e)}
                    </Text>
                    {e.hidden_sources > 0 && (
                      <Text fz="xs" c="dimmed">
                        {t("entitiesPage.hiddenSources", { count: e.hidden_sources })}
                      </Text>
                    )}
                  </Table.Td>
                  <Table.Td>
                    <ScanStatus name={e.name} scan={e.scan} />
                  </Table.Td>
                </ListRow>
              )}
            />
          )
        }
      >
        {panelBody}
      </SplitPane>
    </>
  );
}
