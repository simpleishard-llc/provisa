// Copyright (c) 2026 Kenneth Stott
// Canary: 7bda817f-fc9f-4741-ac6d-1baad6e30944
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// Admin › Domains: the org's domains, and the settings whose subject they are.

import { useCallback, useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Alert, Badge, Group, SimpleGrid, Stack, Table, Text, TextInput } from "@mantine/core";
import { Select } from "../Select";
import { FolderTree } from "lucide-react";
import { PeopleMultiPicker } from "../entitlements/PeoplePicker";
import {
  useCreateDomain,
  useDeleteDomain,
  useDeleteDomains,
  useDomains,
  useRoles,
} from "../../hooks/useAdminQueries";
import { useTagAssignments } from "../../hooks/useTagQueries";
import { useDependentsDialog } from "../../hooks/useDependentsDialog";
import { baseTagId, domainAliasMap, domainGqlAlias, type Domain } from "../../types/admin";
import { assignableDomainIds } from "../../lib/internalDomains";
import { OwnerResolutionIcon } from "../OwnerResolution";
import { PageTitle } from "../PageTitle";
import { CollapsibleItem, Collapsibles } from "../collapsible/Collapsible";
import { DetailFields } from "../detail/DetailFields";
import { EntityLink } from "../EntityLink";
import { FormField, FormFooter, FormIdentifiers, FormLayout } from "../form/FormLayout";
import { useRequiredFields } from "../form/useRequiredFields";
import { ListBulkBar } from "../list/ListBulkBar";
import { ListEmpty, ListHead, ListItems, ListPager, ListRow, ListTable } from "../list/ListTable";
import { PanelDelete } from "../list/PanelDelete";
import { PanelActions, SplitPane } from "../list/SplitPane";
import { useListSelection } from "../list/listSelection";
import { useRememberedDetail } from "../list/useDetailParam";
import { detailListOf, searchNarrowing, shownBy } from "../list/leftOut";
import { LIST_PAGE_SIZE, useListSortGroup, type ListColumn } from "../list/useListSortGroup";
import { useUrlFilter } from "../list/useUrlFilter";
import { FilterInput } from "./FilterInput";
import {
  ApolloSubgraphCard,
  DomainModeCard,
  NameClashPolicyCard,
  NamingConventionsCard,
  OrgProcessingCards,
} from "./settingsCards";
import { DefaultReadRolesCard } from "./DefaultReadRolesCard";
import { TagControl } from "../TagControl";
import { PageActions } from "../PageActions";
import { PageCommand } from "../PageCommand";
import { notifySuccess } from "../../lib/notifySuccess";
import { CreateButton } from "../CreateButton";

/** REQ-2219 (amended 2026-11-24): what a domain's Steward field names, people and roles as
 * entered. */
const namedStewards = (d: Domain) => [...d.stewardField.people, ...d.stewardField.roles];

/** A domain's stewards as its row shows them: its field as entered, or with none of its own the
 * people it answers to (REQ-1363). */
const shownStewards = (d: Domain) =>
  namedStewards(d).length > 0 ? namedStewards(d) : d.effectiveStewards;

/**
 * REQ-2277: the object management anatomy -- the header (title, filter, Add), the domains listed,
 * and a row opening the domain's panel (?domain=<id>), where it is read and deleted. Adding one
 * opens its form in the same panel. REQ-1349, REQ-2400: the org's domain mode is set here too, the
 * tab whose subject is domains, so a single-domain org (no list) can turn them on.
 */
export function DomainsTab({
  title,
  domainsEnabled,
  onDomainModeChanged,
}: {
  title: string;
  domainsEnabled: boolean;
  /** REQ-2400: told when the switch turned domains on or off, so the page reads the mode again. */
  onDomainModeChanged: () => void;
}) {
  const { t } = useTranslation();
  // REQ-1918: a delete is refused while anything depends on the object; this lists them.
  const refusal = useDependentsDialog();
  const { domains, loading, refetch: refetchDomains } = useDomains();
  const { roles } = useRoles();
  // REQ-1377: each domain's tags, as its row's badges show them; its panel changes them.
  const { tagAssignments } = useTagAssignments();
  const tagsOf = useMemo(() => {
    const held = new Map<string, string[]>();
    for (const a of tagAssignments) {
      if (a.objectType !== "domain") continue;
      const domain = a.domainId as string;
      held.set(domain, [...(held.get(domain) ?? []), a.tagId]);
    }
    return (id: string) => held.get(id) ?? [];
  }, [tagAssignments]);
  const { createDomain } = useCreateDomain();
  const { deleteDomain } = useDeleteDomain();
  // REQ-2219 (amended 2026-11-23): the roles a Steward field may name, those holding domain_steward.
  const stewardRoleOptions = roles
    .filter((r) => r.effectiveCapabilities.includes("domain_steward"))
    .map((r) => r.id);

  const [adding, setAdding] = useState(false);
  const [newId, setNewId] = useState("");
  const [newDesc, setNewDesc] = useState("");
  const [newAlias, setNewAlias] = useState("");
  // REQ-1363: the domain the new one sits under; "" = none.
  const [newParent, setNewParent] = useState("");
  // REQ-609, REQ-2219 (amended 2026-11-23): the new domain's Steward field names people.
  const [newStewards, setNewStewards] = useState<string[]>([]);
  // ...and roles (every holder of each a steward).
  const [newStewardRoles, setNewStewardRoles] = useState<string[]>([]);
  // The last domain change's outcome: done (green), or the server's refusal or error (red).
  // A refusal stays in place; an add or delete is a toast (REQ-2386).
  const [domainProblem, setDomainProblem] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const required = useRequiredFields({ id: newId });
  const onStewardSearchError = useCallback(
    (e: unknown) => setDomainProblem(e instanceof Error ? e.message : String(e)),
    [],
  );
  const [search, setSearch] = useUrlFilter();

  // REQ-471: each domain's alias as its root fields are named, every one its own.
  const aliases = useMemo(() => domainAliasMap(domains), [domains]);
  const userDomains = useMemo(() => {
    const assignable = new Set(assignableDomainIds(domains.map((d) => d.id)));
    return domains.filter((d) => assignable.has(d.id));
  }, [domains]);
  // REQ-1940: sort and group are the shared list mechanism.
  // REQ-2277 rule 9: a domain is open only while the search shows its row.
  const searchNarrowed = useMemo(
    () =>
      searchNarrowing<Domain>(
        t,
        search,
        () => setSearch(""),
        // Every text a domain's row shows.
        (d) => [
          d.id,
          d.description,
          aliases[d.id],
          d.parentDomainId,
          ...shownStewards(d),
          namedStewards(d).length === 0 && d.stewards.length === 0 && d.effectiveStewards.length > 0
            ? t("adminPage.stewardInherited")
            : "",
          ...tagsOf(d.id),
        ],
      ),
    [t, search, setSearch, aliases, tagsOf],
  );
  const shownDomains = useMemo(
    () => shownBy(userDomains, [searchNarrowed]),
    [userDomains, searchNarrowed],
  );
  const columns: ListColumn<Domain>[] = [
    { key: "id", label: t("adminPage.colId"), sortValue: (d) => d.id },
    {
      key: "description",
      label: t("adminPage.colDescription"),
      sortValue: (d) => d.description ?? "",
    },
    { key: "alias", label: t("adminPage.colGqlAlias"), sortValue: (d) => aliases[d.id] },
    {
      key: "parent",
      label: t("adminPage.colParentDomain"),
      sortValue: (d) => d.parentDomainId ?? "",
      groupValue: (d) => d.parentDomainId ?? "",
    },
    {
      key: "steward",
      label: t("adminPage.colSteward"),
      sortValue: (d) => d.effectiveStewards.join(", "),
      groupValue: (d) => d.effectiveStewards.join(", "),
    },
    {
      key: "tags",
      label: t("tableSections.tags"),
      sortValue: (d) => tagsOf(d.id).join(", "),
      groupValue: (d) => tagsOf(d.id).join(", "),
    },
  ];
  const sortGroup = useListSortGroup(shownDomains, columns, "domains");
  // REQ-2240: domains selected and deleted together.
  const shownIds = useMemo(() => shownDomains.map((d) => d.id), [shownDomains]);
  const selection = useListSelection(shownIds);
  const deleteDomains = useDeleteDomains();
  // `?domain=<id>` (a graph's or a refused delete's link, detailHref) opens that domain's panel.
  const detail = useRememberedDetail(
    "domains",
    detailListOf(
      t,
      loading || !domainsEnabled ? null : userDomains,
      (d) => d.id,
      (d) => d.id,
      [searchNarrowed],
    ),
  );
  const open = userDomains.find((d) => d.id === detail.id) ?? null;
  // A linked domain (a graph's or a refused delete's link) is shown on its page of the list and
  // brought into view.
  const linked = detail.id;
  const [seeded, setSeeded] = useState<string | null>(null);
  if (linked !== seeded && shownDomains.length > 0) {
    setSeeded(linked);
    const at = sortGroup.items.findIndex((item) => item.type === "row" && item.row.id === linked);
    if (at >= 0) sortGroup.setPage(Math.floor(at / LIST_PAGE_SIZE));
  }
  useEffect(() => {
    if (linked === null) return;
    document
      .querySelector(`[data-testid="domain-row-${CSS.escape(linked)}"]`)
      ?.scrollIntoView({ block: "center" });
  }, [linked, sortGroup.page, shownDomains.length]);

  const closeAdd = () => {
    setAdding(false);
    setNewId("");
    setNewDesc("");
    setNewAlias("");
    setNewParent("");
    setNewStewards([]);
    setNewStewardRoles([]);
  };

  const handleAdd = async () => {
    if (!required.validate()) return;
    const id = newId.trim();
    setDomainProblem(null);
    setSaving(true);
    let result: Awaited<ReturnType<typeof createDomain>>;
    try {
      result = await createDomain(
        id,
        newDesc.trim(),
        newAlias.trim() || null,
        newParent || null,
        newStewards,
        newStewardRoles,
      );
    } catch (e) {
      setDomainProblem(e instanceof Error ? e.message : String(e));
      return;
    } finally {
      setSaving(false);
    }
    // A refusal (a reserved word, an id in use) is said, and the form stays open to correct it.
    if (!result.success) {
      setDomainProblem(result.message);
      return;
    }
    await refetchDomains();
    closeAdd();
    notifySuccess(t("adminPage.domainAdded", { id }));
    detail.open(id);
  };

  const handleDelete = async (id: string): Promise<boolean> => {
    const result = await deleteDomain(id);
    if (refusal.refused(result, id)) return false;
    if (!result.success) throw new Error(result.message);
    await refetchDomains();
    detail.close({ only: id });
    notifySuccess(t("adminPage.domainDeleted", { id }));
    return true;
  };

  const stewardsCell = (d: Domain) => (
    <Group gap={4} wrap="nowrap">
      <Text fz="sm" data-testid={`domain-stewards-${d.id}`}>
        {shownStewards(d).length > 0 ? shownStewards(d).join(", ") : "—"}
      </Text>
      {/* REQ-1363: no steward of its own -- it answers to an ancestor's. */}
      {namedStewards(d).length === 0 &&
        d.stewards.length === 0 &&
        d.effectiveStewards.length > 0 && (
          <Text fz="xs" c="dimmed" data-testid="steward-inherited">
            {t("adminPage.stewardInherited")}
          </Text>
        )}
      {shownStewards(d).length > 0 && (
        <OwnerResolutionIcon
          refs={shownStewards(d)}
          ariaLabel={t("adminPage.resolveSteward", { id: d.id })}
        />
      )}
    </Group>
  );

  const addForm = (
    <FormLayout data-testid="new-domain-form">
      <FormIdentifiers>
        <FormField size="medium">
          <TextInput
            label={t("adminPage.colId")}
            data-testid="new-domain-id"
            value={newId}
            onChange={(e) => setNewId(e.currentTarget.value)}
            placeholder={t("adminPage.domainIdPlaceholder")}
            {...required.field("id")}
          />
        </FormField>
      </FormIdentifiers>
      <FormField size="long">
        <TextInput
          label={t("adminPage.colDescription")}
          data-testid="new-domain-desc"
          value={newDesc}
          onChange={(e) => setNewDesc(e.currentTarget.value)}
        />
      </FormField>
      <FormField size="medium" hint={t("adminPage.parentDomainHint")}>
        <Select
          label={t("adminPage.colParentDomain")}
          data-testid="new-domain-parent"
          data={userDomains.map((d) => d.id)}
          value={newParent || null}
          onChange={(v) => setNewParent(v ?? "")}
          placeholder={t("adminPage.noParentDomain")}
          clearable
          searchable
        />
      </FormField>
      <FormField size="long" hint={t("adminPage.stewardsHint")}>
        <PeopleMultiPicker
          label={t("adminPage.colSteward")}
          value={newStewards}
          onChange={setNewStewards}
          roleOptions={stewardRoleOptions}
          roles={newStewardRoles}
          onRolesChange={setNewStewardRoles}
          onError={onStewardSearchError}
          testId="new-domain-stewards"
        />
      </FormField>
      <FormField size="medium">
        <TextInput
          label={t("adminPage.colGqlAlias")}
          data-testid="new-domain-alias"
          value={newAlias}
          onChange={(e) => setNewAlias(e.currentTarget.value)}
          placeholder={
            newId.trim()
              ? t("adminPage.domainAliasPlaceholderDefault", {
                  alias: domainGqlAlias({ id: newId.trim(), graphqlAlias: null }),
                })
              : undefined
          }
        />
      </FormField>
      <FormFooter
        panel
        onSave={() => void handleAdd()}
        onCancel={closeAdd}
        saving={saving}
        saveProps={{ "data-testid": "new-domain-save" }}
      />
    </FormLayout>
  );

  const domainView = (d: Domain) => (
    <Stack gap="sm" data-testid={`domain-detail-${d.id}`}>
      <PanelActions>
        <fieldset className="panel-action-set">
          <PanelDelete
            itemKey={d.id}
            title={t("adminPage.deleteDomainTitle", { id: d.id })}
            consequence={t("adminPage.deleteDomainConsequence")}
            ariaLabel={t("adminPage.deleteDomain", { id: d.id })}
            confirmLabel={t("common.delete")}
            testId={`domain-delete-${d.id}`}
            onDelete={() => handleDelete(d.id)}
          />
        </fieldset>
      </PanelActions>
      <DetailFields
        testId={`domain-read-${d.id}`}
        fields={[
          { label: t("adminPage.colId"), value: d.id },
          { label: t("adminPage.colDescription"), value: d.description },
          {
            label: t("adminPage.colGqlAlias"),
            value: (
              <Text ff="monospace" fz="sm" component="span">
                {aliases[d.id]}
              </Text>
            ),
          },
          { label: t("adminPage.colParentDomain"), value: d.parentDomainId },
          { label: t("adminPage.colSteward"), value: stewardsCell(d) },
          // REQ-1375 (amended 2026-12-08, TECHNICAL DOMAINS): technical here makes every table of
          // the domain technical, those registered later too.
          {
            label: t("tableSections.tags"),
            testId: `domain-tags-${d.id}`,
            value: <TagControl objectType="domain" domainId={d.id} />,
          },
        ]}
      />
    </Stack>
  );

  return (
    <>
      {refusal.dialog}
      <div className="page-header">
        <PageTitle icon={FolderTree}>{title}</PageTitle>
        {domainsEnabled && (
          <FilterInput
            value={search}
            onChange={(v) => {
              setSearch(v);
            }}
            placeholder={t("adminPage.domainsFilterPlaceholder")}
            testId="domains-filter"
          />
        )}
        <PageActions>
          {domainsEnabled && (
            <PageCommand
              description={t("pageCommands.addDomain")}
              docs="access-model/#domain-hierarchy"
            >
              <CreateButton
                label={t("adminPage.addDomainLabel")}
                open={adding}
                closeLabel={t("adminPage.closeForm")}
                onClick={() => (adding ? closeAdd() : setAdding(true))}
                data-testid="new-domain-open"
              />
            </PageCommand>
          )}
        </PageActions>
      </div>
      <Stack gap="lg">
        {/* REQ-2400: the switch that turns domains on stands outside the settings panel, so an
            install that runs with domains off sees it without opening anything. */}
        <DomainModeCard
          onApplied={() => {
            refetchDomains();
            onDomainModeChanged();
          }}
        />
        <Collapsibles id="admin.domains.settings" testId="domain-settings-panel">
          <CollapsibleItem
            value="settings"
            defaultOpen={false}
            title={t("adminPage.settingsPanel")}
          >
            <SimpleGrid cols={{ base: 1, md: 2 }} spacing="lg">
              <NamingConventionsCard />
              <OrgProcessingCards />
              <NameClashPolicyCard />
              <ApolloSubgraphCard />
              <DefaultReadRolesCard />
            </SimpleGrid>
          </CollapsibleItem>
        </Collapsibles>
        {domainProblem && (
          <Alert color="red" variant="light" data-testid="domain-msg">
            {domainProblem}
          </Alert>
        )}
        {domainsEnabled && (
          <SplitPane
            outOfList={detail.outOfList}
            testId="domains-split"
            storageKey="provisa.domains.detailWidth"
            title={adding ? t("adminPage.addDomain") : (open?.id ?? "")}
            onClose={() => {
              closeAdd();
              detail.close();
            }}
            closeOnEscape={!adding}
            labels={{
              panel: t("adminPage.domainPanel"),
              resize: t("tablesPage.resizeDetail"),
              expand: t("tablesPage.expandDetail"),
              restore: t("tablesPage.restoreDetail"),
              close: t("tablesPage.closeDetail"),
              backToList: t("tablesPage.backToList"),
            }}
            list={
              <Stack gap="sm">
                <ListBulkBar
                  selection={selection}
                  nameOf={(id) => id}
                  onDelete={deleteDomains}
                  testId="domains-bulk"
                />
                <ListTable minWidth={480} testId="domains-list" selection={selection}>
                  <ListHead
                    sortGroup={sortGroup}
                    columns={[
                      { col: "id" },
                      { col: "description" },
                      { col: "alias" },
                      { col: "parent" },
                      { col: "steward" },
                      { col: "tags" },
                    ]}
                  />
                  <Table.Tbody>
                    {shownDomains.length === 0 && (
                      <ListEmpty colSpan={6} testId="domains-empty">
                        {/* A list a filter emptied says so, never that none is defined. */}
                        {userDomains.length === 0
                          ? t("adminPage.noDomains")
                          : t("adminPage.noDomainsMatch")}
                      </ListEmpty>
                    )}
                    <ListItems
                      state={sortGroup}
                      colSpan={6}
                      rowKey={(d) => d.id}
                      render={(d) => (
                        <ListRow
                          selected={!adding && d.id === detail.id}
                          testId={`domain-row-${d.id}`}
                          onClick={() => {
                            closeAdd();
                            if (detail.id === d.id) detail.close();
                            else detail.open(d.id);
                          }}
                        >
                          <Table.Td>{d.id}</Table.Td>
                          <Table.Td>{d.description || "—"}</Table.Td>
                          <Table.Td>
                            <Text c="dimmed" ff="monospace" fz="sm">
                              {aliases[d.id]}
                            </Text>
                          </Table.Td>
                          <Table.Td>{d.parentDomainId || "—"}</Table.Td>
                          <Table.Td>{stewardsCell(d)}</Table.Td>
                          <Table.Td>
                            <Group gap={4} data-testid={`domain-row-tags-${d.id}`}>
                              {tagsOf(d.id).map((tag) => (
                                <Badge key={tag} size="xs" variant="light">
                                  {/* REQ-2277 rule 6; REQ-1467: a value of a parameterized tag
                                      links to the tag it is of. */}
                                  <EntityLink kind="tag" id={baseTagId(tag)}>
                                    {tag}
                                  </EntityLink>
                                </Badge>
                              ))}
                            </Group>
                          </Table.Td>
                        </ListRow>
                      )}
                    />
                  </Table.Tbody>
                </ListTable>
                <ListPager state={sortGroup} />
              </Stack>
            }
          >
            {adding ? addForm : open !== null ? domainView(open) : null}
          </SplitPane>
        )}
      </Stack>
    </>
  );
}
