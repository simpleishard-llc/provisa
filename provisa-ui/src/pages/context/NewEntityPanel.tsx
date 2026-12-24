// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 3d7f0b52-6c1e-4a98-9e4d-b18a52c7f603
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-24, AN ENTITY CAN ALSO BE STARTED FROM THE ENTITIES PAGE, AND IT IS
// STILL MADE FROM A TERM): what + Entity opens in the Entities page's detail panel. It asks first
// for the term: the glossary terms of the domains in view, those that can become an entity first,
// each other with the server's reason and a link to what fixes it. Choosing a term opens the form
// Make an entity opens on it (MakeEntityForm). Where no term fits, it leads to creating one in the
// glossary with the name typed.

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Alert, Button, Group, Loader, Table, Text } from "@mantine/core";
import { ArrowLeft } from "lucide-react";
import { fetchEntityTerms, type EntityTerm } from "../../api/entities";
import { EntityLink, EntityPageLink } from "../../components/EntityLink";
import { FilterInput } from "../../components/admin/FilterInput";
import { MakeEntityForm } from "../../components/admin/TermEntityAction";
import { termLabel } from "../../components/admin/termLabel";
import { FormFooter } from "../../components/form/FormLayout";
import { EmptyState } from "../../components/list/EmptyState";
import { CountStrip } from "../../components/list/CountStrip";
import { FilterLine } from "../../components/list/FilterLine";
import { ListRow } from "../../components/list/ListTable";
import { PanelBody } from "../../components/list/PanelBody";
import { SortGroupTable } from "../../components/list/SortGroupTable";
import { undoNarrowingAction } from "../../components/list/emptyStateAction";
import { searchNarrowing, shownBy } from "../../components/list/leftOut";
import { useLeaveGuard } from "../../components/list/panelLeave";
import { useCapability } from "../../hooks/useCapability";
import { serverMessage } from "../../i18n/serverMessage";
import { newTermHref } from "../../lib/entityHref";
import { useViewDomains } from "../../lib/viewDomains";

export function NewEntityPanel({
  onPicked,
  onCancel,
  onMade,
}: {
  /** The name of the term the form is open on; null while one is being chosen. */
  onPicked: (name: string | null) => void;
  onCancel: () => void;
  onMade: (name: string) => Promise<void>;
}) {
  const { t } = useTranslation();
  const [search, setSearch] = useState("");
  const [picked, setPicked] = useState<EntityTerm | null>(null);
  const pick = (term: EntityTerm | null) => {
    setPicked(term);
    onPicked(term === null ? null : term.name);
  };
  if (picked === null)
    return <TermPicker search={search} setSearch={setSearch} onPick={pick} onCancel={onCancel} />;
  return (
    <MakeEntityForm
      above={<AnotherTerm onClick={() => pick(null)} />}
      termId={picked.term_id}
      what={t("termEntity.makeTitle", { name: picked.name })}
      onCancel={onCancel}
      onMade={(name) => void onMade(name)}
    />
  );
}

function AnotherTerm({ onClick }: { onClick: () => void }) {
  const { t } = useTranslation();
  const guard = useLeaveGuard();
  return (
    <Group>
      <Button
        variant="subtle"
        size="compact-sm"
        leftSection={<ArrowLeft size={14} />}
        onClick={() => guard(onClick)}
        data-testid="new-entity-another-term"
      >
        {t("entitiesPage.anotherTerm")}
      </Button>
    </Group>
  );
}

function TermPicker({
  search,
  setSearch,
  onPick,
  onCancel,
}: {
  search: string;
  setSearch: (v: string) => void;
  onPick: (term: EntityTerm) => void;
  onCancel: () => void;
}) {
  const { t } = useTranslation();
  const within = useViewDomains();
  const [terms, setTerms] = useState<EntityTerm[] | null>(null);
  const [problem, setProblem] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    fetchEntityTerms(within).then(
      (read) => {
        if (!live) return;
        setProblem(null);
        setTerms(read.terms);
      },
      (e: Error) => live && setProblem(e.message),
    );
    return () => {
      live = false;
    };
  }, [within]);

  const named = (terms ?? []).map((term) => ({ ...term, id: term.term_id }));
  const narrowings = [
    searchNarrowing<EntityTerm>(
      t,
      search,
      () => setSearch(""),
      (term) => [
        term.name,
        term.definition,
        ...term.tables.map((table) => table.name),
        ...term.domains,
        hiddenTables(term),
        reasonOf(term),
        term.refusal === null ? null : fixOf(term),
      ],
    ),
  ];
  const shown = shownBy(terms ?? [], narrowings);
  function hiddenTables(term: EntityTerm): string | null {
    return term.hidden_tables > 0
      ? t("entitiesPage.hiddenSources", { count: term.hidden_tables })
      : null;
  }
  /** What the link beside a refusal says. */
  function fixOf(term: EntityTerm): string {
    return term.entity !== null
      ? t("termEntity.open", { name: term.entity })
      : t("entitiesPage.pickOpenTerm");
  }
  return (
    <PanelBody data-testid="new-entity">
      <Text fz="sm" c="dimmed">
        {t("entitiesPage.pickIntro")}
      </Text>
      <FilterLine
        filter={
          <FilterInput
            value={search}
            onChange={setSearch}
            placeholder={t("entitiesPage.pickSearch")}
            testId="new-entity-search"
            remember={false}
          />
        }
        counts={terms !== null && <CountStrip items={shown} testId="new-entity-counts" />}
      />
      {problem !== null && (
        <Alert color="red" data-testid="new-entity-problem">
          {problem}
        </Alert>
      )}
      {terms === null && problem === null && <Loader size="xs" />}
      {terms !== null && terms.length > 0 && shown.length === 0 && (
        <EmptyState
          message={t("glossaryTab.noMatch")}
          action={undoNarrowingAction(t, terms, narrowings)}
          testId="new-entity-none"
        />
      )}
      {shown.length > 0 && (
        <SortGroupTable
          testPrefix="new-entity-terms"
          testId="new-entity-terms"
          rows={shown}
          columns={[
            {
              key: "term",
              label: t("entitiesPage.termLabel"),
              sortValue: (term) => term.name,
            },
            {
              key: "grounded",
              label: t("glossaryTab.colGroundedTo"),
              sortValue: (term) => term.tables.map((table) => table.name).join(", "),
            },
          ]}
          headers={[{ col: "term" }, { col: "grounded" }]}
          colSpan={2}
          rowKey={(term) => term.term_id}
          render={(term) => (
            <ListRow
              key={term.term_id}
              testId={`new-entity-term-${term.term_id}`}
              aria-disabled={term.refusal !== null || undefined}
              onClick={term.refusal === null ? () => onPick(term) : undefined}
            >
              <Table.Td>
                <Text fz="sm" fw={600} c={term.refusal === null ? undefined : "dimmed"}>
                  {termLabel({ ...term, id: term.term_id }, named)}
                </Text>
                {term.definition && (
                  <Text fz="xs" c="dimmed" lineClamp={2}>
                    {term.definition}
                  </Text>
                )}
                {term.refusal !== null && (
                  <Text fz="xs" data-testid={`new-entity-reason-${term.term_id}`}>
                    {reasonOf(term)}{" "}
                    <EntityLink
                      kind={term.entity !== null ? "entity" : "term"}
                      id={term.entity ?? term.term_id}
                      testId={`new-entity-fix-${term.term_id}`}
                    >
                      {fixOf(term)}
                    </EntityLink>
                  </Text>
                )}
              </Table.Td>
              <Table.Td>
                {term.tables.map((table) => (
                  <Text key={table.table_id} fz="xs">
                    <EntityLink kind="table" id={table.table_id}>
                      {table.name}
                    </EntityLink>
                  </Text>
                ))}
                {term.hidden_tables > 0 && (
                  <Text fz="xs" c="dimmed">
                    {hiddenTables(term)}
                  </Text>
                )}
              </Table.Td>
            </ListRow>
          )}
        />
      )}
      {terms !== null && <NoTermFits name={search.trim()} />}
      <FormFooter panel onCancel={onCancel} />
    </PanelBody>
  );
}

/** Why Make an entity refuses ``term``, in the reader's language; null for one it takes. */
function reasonOf(term: EntityTerm): string | null {
  return term.refusal === null ? null : serverMessage(term.refusal, term.refusal.message);
}

/** An entity needs a term first: to whoever may add one, the glossary's own form, with the name
 * typed here. */
function NoTermFits({ name }: { name: string }) {
  const { t } = useTranslation();
  const mayAdd = useCapability("glossary_rw");
  return (
    <Text fz="sm" data-testid="new-entity-no-term">
      {t("entitiesPage.pickNoTerm")}{" "}
      {mayAdd ? (
        <EntityPageLink href={newTermHref(name)} inherit testId="new-entity-create-term">
          {name === "" ? t("entitiesPage.pickCreate") : t("entitiesPage.pickCreateNamed", { name })}
        </EntityPageLink>
      ) : (
        t("glossaryTab.emptyReadOnly")
      )}
    </Text>
  );
}
