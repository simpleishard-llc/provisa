// Copyright (c) 2026 Kenneth Stott
// Canary: 9c9d740c-8fca-47e8-ad1a-32409bac647d
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A relationship's detail, shown in the page's right-hand panel: what it joins, or the form that
// edits it. Its actions sit in the panel's pinned head; the form's Save and Cancel take their
// place while it is open.

import { useContext, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { FormFooter } from "../form/FormLayout";
import { ActionIcon, Group, Text } from "@mantine/core";
import { Pencil, ArrowLeftRight } from "lucide-react";
import type { Relationship, ListedTable } from "../../types/admin";
import type { TrackedFunction } from "../../api/actions";
import { unpairedKeys, type RelForm } from "./relationship-types";
import { sectionErrors } from "./relationshipErrors";
import {
  RELATIONSHIP_SECTIONS,
  useRelationshipSection,
  type RelationshipSection,
} from "./relationshipSections";
import { RelationshipSectionTabs } from "./RelationshipSectionTabs";
import { RelationshipRead } from "./RelationshipRead";
import { RelationshipRepeats } from "./RelationshipRepeats";
import { RelationshipEdit } from "./RelationshipEdit";
import { PanelActions } from "../list/SplitPane";
import { PanelBody, PanelSection, PanelStrip } from "../list/PanelBody";
import { PanelExpandedContext } from "../list/panelActions";
import { PanelDelete } from "../list/PanelDelete";
import { PanelDuplicate } from "../list/PanelDuplicate";
import { Tip } from "../Tip";
import { RelationshipQueryLinks } from "./RelationshipQueryLinks";
import { relationshipQueryRef } from "./relationshipQueries";
import { useRelationshipSurfaces } from "./useRelationshipSurfaces";

interface RelationshipDetailProps {
  rel: Relationship;
  /** The section in view, kept by the page in the address; without them the detail keeps its own. */
  section?: RelationshipSection;
  onSection?: (section: RelationshipSection) => void;
  editingRel: RelForm | null;
  setEditingRel: (f: RelForm | null) => void;
  canManage: boolean;
  onStartEdit: () => void;
  /** Opens the create form filled from this relationship, under a new id. */
  onDuplicate: () => void;
  /** Opens the form that creates this relationship's reverse; absent while it cannot be offered. */
  onReverse?: () => void;
  /** REQ-2198: resolves once the relationship is deleted and the list read again (PanelDelete). */
  onDelete: () => Promise<boolean | void>;
  onEditSave: () => void;
  saving: string | null;
  /** What the form says of a save that did not go through. */
  problem: string;
  tables: ListedTable[];
  /** Reads the registered tables again: a relationship's table the list lacks is looked up once. */
  refetchTables: () => Promise<unknown>;
  functions: TrackedFunction[];
  tableDomainById: Record<string, string>;
  domainsEnabled: boolean;
  /** REQ-2249: opens the form of the code resolver set ``set`` this relationship is part of. */
  onChangeResolver?: (set: string) => void;
  /** REQ-2249: retires the code resolver set ``set``, all of it. */
  onRetireResolver?: (set: string) => Promise<boolean | void>;
  /** REQ-2252: the acting roles, whose names the relationship's query links use; null while none. */
  actingRole: string | null;
}

export function RelationshipDetail({
  rel: r,
  section,
  onSection,
  editingRel,
  setEditingRel,
  canManage,
  onStartEdit,
  onDuplicate,
  onReverse,
  onDelete,
  onEditSave,
  saving,
  problem,
  tables,
  refetchTables,
  functions,
  tableDomainById,
  domainsEnabled,
  onChangeResolver,
  onRetireResolver,
  actingRole,
}: RelationshipDetailProps) {
  const { t } = useTranslation();
  const [inView, setInView] = useRelationshipSection(section, onSection);
  // REQ-2366: expanded, the panel shows its four sections together, with no tabs.
  const expanded = useContext(PanelExpandedContext);
  const surfaces = useRelationshipSurfaces(actingRole);
  const queryRef = r.withdrawn ? null : relationshipQueryRef(r, tables);
  // A table the relationship names that the cached list lacks (registered or changed since it was
  // read) is read again once, never silently dropping the links; if it is still missing, say so.
  // A withdrawn relationship (REQ-1921) is served to no role: it has no query to link to.
  const missingKey = r.withdrawn
    ? ""
    : [r.sourceTableId, r.targetTableId, r.viaTableId]
        .filter((id): id is number => id !== null && !tables.some((tb) => tb.id === id))
        .join(",");
  const [lookedUp, setLookedUp] = useState<{ key: string; error: string | null } | null>(null);
  useEffect(() => {
    if (missingKey === "") return;
    let live = true;
    refetchTables().then(
      () => live && setLookedUp({ key: missingKey, error: null }),
      (e: unknown) =>
        live && setLookedUp({ key: missingKey, error: e instanceof Error ? e.message : String(e) }),
    );
    return () => {
      live = false;
    };
  }, [missingKey, refetchTables]);
  const linksUnavailable =
    queryRef === null && missingKey !== "" && lookedUp?.key === missingKey ? lookedUp : null;
  // REQ-2249: one of a code resolver set's objects is changed and retired with the set.
  const set = r.codeResolver ?? null;
  const unpaired = editingRel === null ? null : unpairedKeys(editingRel);
  const contentOf = (shown: RelationshipSection) =>
    editingRel === null ? (
      <RelationshipRead
        rel={r}
        section={shown}
        junction={tables.find((tb) => tb.id === r.viaTableId)}
        tableDomainById={tableDomainById}
        domainsEnabled={domainsEnabled}
      />
    ) : (
      <RelationshipEdit
        rel={r}
        section={shown}
        form={editingRel}
        setForm={setEditingRel}
        tables={tables}
        functions={functions}
        domainsEnabled={domainsEnabled}
      />
    );

  return (
    <PanelBody>
      {r.withdrawn && (
        <Text fz="sm" c="dimmed" data-testid="relationship-detail-withdrawn">
          {t("relationshipRow.withdrawnNote")}
        </Text>
      )}
      {set !== null && (
        <Text fz="sm" c="dimmed" data-testid="relationship-detail-resolver-note">
          {t("relationshipRow.resolverNote", { resolver: set })}
        </Text>
      )}
      {/* REQ-1652: read on every tab and while the form corrects it. A withdrawn relationship is
          read by no role, and a function's result is no table to check. */}
      {canManage && !r.withdrawn && !r.targetFunctionName && <RelationshipRepeats rel={r} />}
      {canManage && editingRel === null && set !== null && (
        <PanelActions>
          <fieldset className="panel-action-set">
            <Group gap="sm">
              <Tip text={t("relationshipRow.changeResolver")} named>
                <ActionIcon
                  aria-label={t("relationshipRow.changeResolver")}
                  disabled={!onChangeResolver}
                  onClick={(e) => {
                    e.stopPropagation();
                    onChangeResolver?.(set);
                  }}
                  data-testid="relationship-detail-change-resolver"
                >
                  <Pencil size={14} />
                </ActionIcon>
              </Tip>
              <PanelDelete
                itemKey={set}
                title={t("relationshipRow.retireResolverTitle", { resolver: set })}
                consequence={t("relationshipRow.retireResolverConsequence")}
                ariaLabel={t("relationshipRow.retireResolver")}
                confirmLabel={t("relationshipRow.retireResolver")}
                testId="relationship-detail-retire-resolver"
                onDelete={() => (onRetireResolver ? onRetireResolver(set) : Promise.resolve(false))}
              />
            </Group>
          </fieldset>
        </PanelActions>
      )}
      {/* While the form is open the panel's head is the form's: its Save and Cancel. */}
      {canManage && editingRel === null && set === null && (
        <PanelActions>
          <fieldset className="panel-action-set">
            <Group gap="sm">
              <Tip text={t("relationshipRow.edit")} named>
                <ActionIcon
                  aria-label={t("relationshipRow.edit")}
                  onClick={(e) => {
                    e.stopPropagation();
                    onStartEdit();
                  }}
                >
                  <Pencil size={14} />
                </ActionIcon>
              </Tip>
              <Tip text={t("relationshipRow.generateReverse")} named>
                <ActionIcon
                  aria-label={t("relationshipRow.generateReverse")}
                  disabled={!onReverse}
                  onClick={(e) => {
                    e.stopPropagation();
                    onReverse?.();
                  }}
                >
                  <ArrowLeftRight size={14} />
                </ActionIcon>
              </Tip>
              <PanelDuplicate
                name={String(r.id)}
                onDuplicate={onDuplicate}
                testId="relationship-detail-duplicate"
              />
              <PanelDelete
                itemKey={r.id}
                title={t("relationshipRow.deleteTitle", { id: r.id })}
                consequence={t("relationshipRow.deleteConsequence")}
                ariaLabel={t("relationshipRow.delete")}
                testId="relationship-detail-delete"
                onDelete={onDelete}
              />
            </Group>
          </fieldset>
        </PanelActions>
      )}
      {!editingRel && queryRef !== null && (
        <RelationshipQueryLinks
          rel={queryRef}
          name={String(r.id)}
          heading={t("relationshipRow.queryLinks.heading")}
          surfaces={surfaces}
          testIdPrefix="relationship-detail"
        />
      )}
      {!editingRel && linksUnavailable !== null && (
        <Text fz="sm" c="dimmed" data-testid="relationship-detail-query-links-unavailable">
          {linksUnavailable.error === null
            ? t("relationshipRow.queryLinks.tableMissing", { ids: missingKey })
            : t("relationshipRow.queryLinks.tablesUnread", { error: linksUnavailable.error })}
        </Text>
      )}
      {!expanded && (
        <PanelStrip>
          <RelationshipSectionTabs
            value={inView}
            onChange={setInView}
            errors={editingRel === null ? {} : sectionErrors(editingRel, tables)}
          />
        </PanelStrip>
      )}
      {(expanded ? RELATIONSHIP_SECTIONS : [inView]).map((s) =>
        expanded ? (
          <PanelSection
            key={s}
            title={t(`relationshipSections.${s}`)}
            data-testid={`relationship-section-${s}-panel`}
          >
            {contentOf(s)}
          </PanelSection>
        ) : (
          <PanelBody key={s} data-testid={`relationship-section-${s}-panel`}>
            {contentOf(s)}
          </PanelBody>
        ),
      )}
      {editingRel !== null && (
        <FormFooter
          panel
          problem={problem || undefined}
          onSave={onEditSave}
          saving={!!saving}
          onCancel={() => setEditingRel(null)}
          saveProps={{ "data-testid": "rel-edit-save", disabled: unpaired !== null }}
        />
      )}
    </PanelBody>
  );
}
