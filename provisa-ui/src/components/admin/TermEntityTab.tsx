// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 3e9b7c21-5d4a-4f8e-a1c6-9b2d7e4f0a53
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-03, AN ENTITY IS A PROPERTY OF ITS TERM): the term detail's Entity tab.
// The entity is the term's entity block, so the tab shows and edits the same block the Entities
// page does: the entity's panel (its overview, sources, matching and references), and its edit form
// in its place while editing.

import { useCallback, useEffect, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router-dom";
import { Alert, Group, Loader, Tabs } from "@mantine/core";
import { DetailTabList } from "../detail/DetailTabList";
import { useUrlTab } from "../list/useUrlFilter";
import { fetchEntity, type EntityDetail } from "../../api/entities";
import { notifySuccess } from "../../lib/notifySuccess";
import { EntityEditForm } from "../../pages/context/EntityEditForm";
import { EntityPanel } from "../../pages/context/EntityPanel";
import { GoldenRecordsSection } from "../../pages/context/GoldenRecordsSection";
import { PanelBody } from "../list/PanelBody";
import { detailHref } from "../list/useDetailParam";

const TERM_TABS = ["term", "entity"] as const;
type TermTab = (typeof TERM_TABS)[number];

/** The term detail's tabs: Term (``children``, the term's own sections) and, for a term that is an
 * entity (``entity``, its name), Entity. A term that is no entity shows its sections alone. The tab
 * is in the URL (?termTab=). */
export function TermDetailTabs({
  entity,
  children,
}: {
  entity: string | null;
  children: ReactNode;
}) {
  const { t } = useTranslation();
  const [tab, setTab] = useUrlTab<TermTab>("termTab", TERM_TABS);
  if (entity === null) return <>{children}</>;
  return (
    <Tabs value={tab} onChange={(v) => v && setTab(v as TermTab)} keepMounted={false}>
      <DetailTabList aria-label={t("termEntity.tabs")} data-testid="term-detail-tabs">
        <Tabs.Tab value="term" data-testid="term-detail-tab-term">
          {t("termEntity.tabTerm")}
        </Tabs.Tab>
        <Tabs.Tab value="entity" data-testid="term-detail-tab-entity">
          {t("termEntity.tabEntity")}
        </Tabs.Tab>
      </DetailTabList>
      <Tabs.Panel value="term" pt="sm">
        {children}
      </Tabs.Panel>
      <Tabs.Panel value="entity" pt="sm">
        <TermEntityTab key={entity} name={entity} />
      </Tabs.Panel>
    </Tabs>
  );
}

export function TermEntityTab({ name }: { name: string }) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const [entity, setEntity] = useState<EntityDetail | null>(null);
  const [problem, setProblem] = useState("");
  const [editing, setEditing] = useState(false);
  const [tab, setTab] = useState("records");

  const load = useCallback(
    () =>
      fetchEntity(name)
        .then(setEntity)
        .catch((e) => setProblem(e instanceof Error ? e.message : String(e))),
    [name],
  );
  // Remounted for another entity (TermDetailTabs keys it by name), so nothing is reset here.
  useEffect(() => {
    void load();
  }, [load]);

  if (problem && entity === null)
    return (
      <Alert color="red" data-testid="term-entity-tab-error">
        {problem}
      </Alert>
    );
  if (entity === null || entity.name !== name)
    return (
      <Group justify="center" py="md" data-testid="term-entity-tab-loading">
        <Loader size="xs" />
      </Group>
    );
  return (
    <div data-testid="term-entity-tab">
      {editing ? (
        <EntityEditForm
          entity={entity}
          onCancel={() => setEditing(false)}
          onSaved={async (requested) => {
            setEditing(false);
            notifySuccess(
              requested > 0
                ? t("entitiesPage.savedRequested", { count: requested })
                : t("entitiesPage.saved"),
            );
            await load();
          }}
        />
      ) : (
        <PanelBody>
          <EntityPanel
            entity={entity}
            tab={tab}
            onTab={setTab}
            // A record has one address, the entity panel's (REQ-2450): it opens there.
            record={null}
            onRecord={(key) => {
              if (key !== null) navigate(detailHref("entities", name, "records", { record: key }));
            }}
            onEdit={() => {
              setEditing(true);
            }}
            onChanged={load}
          />
          <GoldenRecordsSection entity={entity} />
        </PanelBody>
      )}
    </div>
  );
}
