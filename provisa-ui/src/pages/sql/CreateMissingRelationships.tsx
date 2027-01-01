// Copyright (c) 2026 Kenneth Stott
// Canary: 8048b44a-8e70-45fd-9015-cdfa83890f21
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2377 (A MISSING RELATIONSHIP IS OFFERED): the relationships a statement lacks to convert, each
// in the form that adds one, filled in, one after the other. Each is saved as + Relationship saves
// it: made, or sent as a request where the person may not make it.

import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Group, Loader, Title } from "@mantine/core";
import type { MissingRelationship } from "../../api/admin";
import type { ColumnTagChange, TagLossResolution } from "../../api/glossary";
import { TagLossSummary } from "../../components/admin/TagLossSummary";
import { tagLossTitle } from "../../components/admin/tagLoss";
import { AddRelationshipForm } from "../../components/relationships/AddRelationshipForm";
import {
  EMPTY_FORM,
  tableRef,
  type RelForm,
} from "../../components/relationships/relationship-types";
import {
  useAddRelationship,
  type AddOutcome,
} from "../../components/relationships/useAddRelationship";
import { useTables } from "../../hooks/useAdminQueries";
import { domainToSqlName } from "../../naming";
import type { ListedTable } from "../../types/admin";

/** What became of the relationships offered: those made, and those sent as requests with what was
 *  said of each. */
export interface Created {
  made: number;
  requested: { missing: MissingRelationship; said: string }[];
}

/** The form that adds ``missing``, filled in. Its cardinality is left to pick where the tables'
 *  keys do not settle it. */
function formOf(missing: MissingRelationship, tables: ListedTable[]): RelForm {
  const table = (id: number) => {
    const found = tables.find((each) => each.id === id);
    if (!found) throw new Error(`the conversion names table ${id}, which is not listed`);
    return found;
  };
  const source = table(missing.source_table_id);
  const target = table(missing.target_table_id);
  return {
    ...EMPTY_FORM,
    id: `${tableRef(source)}-${missing.source_columns.join("-")}-to-${tableRef(target)}`,
    sourceDomain: domainToSqlName(source.domainId),
    sourceTableId: tableRef(source),
    sourceColumn: missing.source_columns.join(","),
    targetDomain: domainToSqlName(target.domainId),
    targetTableId: tableRef(target),
    targetColumn: missing.target_columns.join(","),
    cardinality: missing.cardinality ?? "",
  };
}

export function CreateMissingRelationships({
  missing,
  onDone,
}: {
  missing: MissingRelationship[];
  /** All of them were saved, or the person cancelled the rest. */
  onDone: (created: Created) => void;
}) {
  const { t } = useTranslation();
  const { tables, loading } = useTables();
  const add = useAddRelationship();
  const [created, setCreated] = useState<Created>({ made: 0, requested: [] });
  // The form as the person changed it; null while it is as it was filled in.
  const [edited, setEdited] = useState<RelForm | null>(null);
  const [saving, setSaving] = useState(false);
  const [problem, setProblem] = useState("");
  const [loses, setLoses] = useState<ColumnTagChange[] | null>(null);

  if (loading) {
    return (
      <Group role="status">
        <Loader size="xs" />
      </Group>
    );
  }
  const step = created.made + created.requested.length;
  const wanted = missing[step];
  const form = edited ?? formOf(wanted, tables);

  const save = async (resolve?: TagLossResolution) => {
    if (!form.id) return;
    setSaving(true);
    setProblem("");
    setLoses(null);
    let added: AddOutcome;
    try {
      added = await add(form, tables, resolve);
    } finally {
      setSaving(false);
    }
    if (added.kind === "loses") return setLoses(added.columns);
    if (added.kind === "refused") return setProblem(added.said);
    const next: Created =
      added.kind === "saved"
        ? { ...created, made: created.made + 1 }
        : {
            ...created,
            requested: [...created.requested, { missing: wanted, said: added.said }],
          };
    if (step + 1 === missing.length) return onDone(next);
    setCreated(next);
    setEdited(null);
  };

  if (loses) {
    return (
      <>
        <Title order={5} mb="sm">
          {tagLossTitle(t, loses, null)}
        </Title>
        <TagLossSummary
          columns={loses}
          into={null}
          saving={saving}
          onMove={(confirm_tag_loss) => void save({ confirm_tag_loss })}
          onCarry={() => void save({ carry_tags: true })}
          onCancel={() => setLoses(null)}
        />
      </>
    );
  }
  return (
    <>
      <Title order={5} mb="sm" data-testid="sql-convert-create-step">
        {missing.length > 1
          ? t("sqlConvert.createStep", { step: step + 1, total: missing.length })
          : t("sqlConvert.createRelationship", { count: 1 })}
      </Title>
      <AddRelationshipForm
        form={form}
        setForm={setEdited}
        tables={tables}
        functions={[]}
        saving={saving ? "new" : null}
        problem={problem}
        tablesOnly
        onSave={() => void save()}
        onCancel={() => onDone(created)}
      />
    </>
  );
}
