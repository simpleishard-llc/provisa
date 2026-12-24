// Copyright (c) 2026 Kenneth Stott
// Canary: 65bcfd42-4b17-426d-ba45-2c9f98473cb5
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { useSearchParams } from "react-router-dom";
import type { TFunction } from "i18next";
import { Alert, Code, Stack, Table, Tabs, Text } from "@mantine/core";
import {
  fetchEntities,
  fetchEntity,
  type EntityDetail,
  type EntitySource,
  type EntitySummary,
} from "../../api/entities";
import { TextScanLine, TextScanSettingsForm } from "./EntityTextScan";
import { EntityPageLink } from "../../components/EntityLink";
import { FilterInput } from "../../components/admin/FilterInput";
import { ListRow } from "../../components/list/ListTable";
import { SortGroupTable } from "../../components/list/SortGroupTable";
import { PanelBody } from "../../components/list/PanelBody";
import { SplitPane } from "../../components/list/SplitPane";
import { useRememberedDetail } from "../../components/list/useDetailParam";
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
import { EntityMapTab } from "./EntityMapTab";

/** REQ-2281 (amended 2026-12-01): the Entities page's tabs; amended 2026-12-03, the map beside the
 * list: the ontology graph flipped (EntityMap). Rule 11 (amended 2026-12-03): the Relationship
 * types and Review tabs are retired. Rule 12: the review of alias suggestions. */
const ENTITY_TABS = ["entities", "map", "aliases", "settings"] as const;
type EntityTab = (typeof ENTITY_TABS)[number];

/** The domains feeding an entity, each once, in name order. */
function feedingDomains(sources: EntitySource[]): string[] {
  return [...new Set(sources.map((s) => s.domain_id))].sort();
}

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
    feedingDomains(e.sources).join(", "),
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
 * setting, normalization, aliases, exclusions, references and its edges, read only), Map (the
 * entity map, leading to the instance graph), Alias review (rule 12: the names that may be other
 * names of an entity) and Settings (text scanning). An entity is made
 * from its term's panel on the Ontology page, never here: the empty list points there. The tab is
 * in the URL (?tab=). Amended 2026-12-04: no domain filter of its own -- the navbar Domains filter
 * narrows the list and the map to the entities whose class term is in a selected domain, and
 * clearing it shows every entity the role reads.
 */
export function EntitiesPage() {
  const { t } = useTranslation();
  const [tab, setTab] = useUrlTab<EntityTab>("tab", ENTITY_TABS);
  const [search, setSearch] = useUrlFilter();
  // No page title (maintainer 2026-12-15): the header is the entities' filter, on their tab only.
  const header = tab === "entities" && (
    <div className="page-header">
      <FilterInput
        value={search}
        onChange={setSearch}
        placeholder={t("entitiesPage.filterPlaceholder")}
        testId="entities-filter"
      />
    </div>
  );
  return (
    <div className="page page-sticky-head" data-testid="entities-page">
      {header}
      <Tabs value={tab} onChange={(v) => v && setTab(v as EntityTab)}>
        <Tabs.List aria-label={t("entitiesPage.tabs")} data-testid="entities-tabs">
          {ENTITY_TABS.map((v) => (
            <Tabs.Tab key={v} value={v} data-testid={`entities-tab-${v}`}>
              {t(`entitiesPage.tab.${v}`)}
            </Tabs.Tab>
          ))}
        </Tabs.List>
      </Tabs>
      {tab === "entities" && <EntitiesTab search={search} setSearch={setSearch} />}
      {tab === "map" && <EntityMapTab />}
      {tab === "aliases" && <EntityAliasReview />}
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

function EntitiesTab({ search, setSearch }: { search: string; setSearch: (v: string) => void }) {
  const { t } = useTranslation();
  const [state, setState] = useState<{ can_create: boolean; entities: EntitySummary[] } | null>(
    null,
  );
  const [error, setError] = useState("");
  const [editing, setEditing] = useState(false);
  const within = useViewDomains();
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

  const load = () =>
    fetchEntities()
      .then(setState)
      .catch((e) => setError(String(e)));
  const loadDetail = (name: string) =>
    fetchEntity(name)
      .then((d) => {
        setRefused(null);
        setFetched(d);
      })
      .catch((e) => setRefused({ name, message: e instanceof Error ? e.message : String(e) }));

  useEffect(() => {
    void load();
  }, []);
  useEffect(() => {
    if (detail.id !== null) void loadDetail(detail.id);
  }, [detail.id]);

  if (error && !state) return <Alert color="red">{error}</Alert>;
  if (!state) return <Text>{t("entitiesPage.loading")}</Text>;

  const shown = shownBy(state.entities, narrowings);
  const panelBody =
    open !== null && editing ? (
      <EntityEditForm
        entity={open}
        onCancel={() => setEditing(false)}
        onSaved={async (requested) => {
          setEditing(false);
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
        <EntityPanel
          entity={open}
          tab={section}
          onTab={detail.setTab}
          record={record}
          onRecord={(key) => detail.setParam("record", key)}
          onEdit={() => setEditing(true)}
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
        title={open !== null ? open.name : refusal !== null ? (detail.id ?? "") : ""}
        onClose={() => {
          setEditing(false);
          detail.close();
        }}
        closeOnEscape={!editing}
        labels={{
          panel: t("entitiesPage.panelLabel"),
          resize: t("tablesPage.resizeDetail"),
          expand: t("tablesPage.expandDetail"),
          restore: t("tablesPage.restoreDetail"),
          close: t("tablesPage.closeDetail"),
          backToList: t("tablesPage.backToList"),
        }}
        list={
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
              state.entities.length === 0 ? (
                <span>
                  {t("entitiesPage.empty")}{" "}
                  <EntityPageLink href="/context/ontology" testId="entities-empty-ontology">
                    {t("entitiesPage.emptyOntology")}
                  </EntityPageLink>
                </span>
              ) : (
                t("entitiesPage.noMatch")
              )
            }
            emptyTestId="entities-empty"
            render={(e) => (
              <ListRow
                key={e.name}
                testId={`entity-row-${e.name}`}
                selected={e.name === detail.id}
                onClick={() => {
                  setEditing(false);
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
                    {feedingDomains(e.sources).join(", ")}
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
        }
      >
        {panelBody}
      </SplitPane>
    </>
  );
}
