// Copyright (c) 2026 Kenneth Stott
// Canary: ade35390-96e5-41ed-9160-8900ebf1430e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A term's panel in Edit mode: one form holding every field a curator can change -- the name, the
// definition, export, the declared domains of a concept, the columns it names (moved away,
// or claimed from another term), the tables it is grounded in, its relationships and its experts.
// Save makes the changes (termDraft.ts) and Cancel drops them. What follows from the term's columns,
// tables and relationships is shown with why it cannot be set here. A class (tables) holds its tables'
// keys and identifiers (tableIdentifiers, REQ-2141 amended 2026-12-07), shown by kind, and claims
// the identifier-tagged column of any table, in another table a ref to it; a key is never moved,
// and an identifier moves only to a class. A property (columns) claims attribute columns, the
// keys and identifiers offered disabled; a concept may do either. A table is offered as the term's Class when every column the
// term holds is that table's key or a reference to it (REQ-2141), each other table saying why not;
// a pick held back only by the term's attribute columns releases them in the draft (REQ-2141
// amended 2026-12-07). The pickers offer no table of a system domain (REQ-2382).

import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  ActionIcon,
  Alert,
  Badge,
  Box,
  Button,
  Group,
  Stack,
  Table,
  Text,
  TextInput,
  Title,
} from "@mantine/core";
import { DataMultiSelect as MultiSelect, Select } from "../Select";
import { ModalLayout } from "../modal/ModalLayout";
import { Trash2 } from "lucide-react";
import {
  ALIASED_EDGE_TYPES,
  generateGlossaryDefinition,
  listClassTables,
  listTermTables,
  TagLossRefused,
  type ClassTable,
  type ColumnTagChange,
  type GlossaryEdge,
  type TagLossResolution,
  type GlossaryExpertKind,
  type GlossaryRelType,
  type GlossaryTermDetail,
} from "../../api/glossary";
import { useAuth } from "../../context/AuthContext";
import { useRelationships, useTables } from "../../hooks/useAdminQueries";
import { DescriptionField } from "../../pages/tables/DescriptionField";
import { TermImpactPreview } from "./TermImpactPreview";
import { servedColumn } from "../../lib/servedNames";
import { modelColumnName, modelTableName, relationName, type SqlNamedTable } from "../../naming";
import { DetailFields } from "../detail/DetailFields";
import { PanelBody } from "../list/PanelBody";
import { FieldGroup, FormField, FormFooter, FormLayout } from "../form/FormLayout";
import { columnKey, columnTerms, type ColumnTerm } from "./claimColumns";
import { GlossaryRelationships } from "./GlossaryRelationships";
import { TagLossSummary } from "./TagLossSummary";
import { tagLossTitle } from "./tagLoss";

/** A table a picker offers, under its domain's SQL name by the name SQL serves it by. */
const tableNameOf = (tb: SqlNamedTable) =>
  relationName({ domainId: tb.domainId, tableName: modelTableName(tb) });
import { TermRoleBadge, TermStatusBadge } from "./TermRoleBadge";
import {
  changes,
  commandColumnKey,
  commandColumnOf,
  draftOf,
  type Change,
  type TermDraft,
} from "./termDraft";
import { useCommandOutputColumns } from "../../hooks/useCommandOutputColumns";
import { useTagAssignments } from "../../hooks/useTagQueries";
import { heldKind, tableIdentifiers, type HeldKind, type IdentifierKind } from "./tableIdentifiers";
import { useViewDomains } from "../../lib/viewDomains";
import { isInternalDomain } from "../../lib/internalDomains";
import { type TermOption } from "./termLabel";

type Option = { value: string; label: string };

/** The label of each way a term holds an identifier column (heldKind). */
const HELD_LABEL: Record<HeldKind, string> = {
  key: "glossaryTab.keyColumn",
  identifier: "glossaryTab.identifierColumn",
  identifierRef: "glossaryTab.identifierRefColumn",
};

export function TermEditForm({
  term,
  otherTermOptions,
  classTermIds,
  relTypeOptions,
  kindOptions,
  memberOptions,
  domainOptions,
  domainsEnabled,
  relLabel,
  navigateToTerm,
  onSaved,
  onCancel,
  onTermCreated,
}: {
  term: GlossaryTermDetail;
  otherTermOptions: TermOption[];
  /** REQ-2141 (amended 2026-12-07): the class terms, the only ones an identifier column moves to. */
  classTermIds: ReadonlySet<number>;
  relTypeOptions: Option[];
  kindOptions: Option[];
  memberOptions: Option[];
  /** The domains a concept can declare. */
  domainOptions: Option[];
  domainsEnabled: boolean;
  relLabel: (options: Option[], relType: string) => string;
  navigateToTerm: (termId: number) => void;
  /** After Save (all of it or up to a refusal): the term is read again; ``removed`` when a move
   * left it with nothing and the server removed it. */
  onSaved: (done: boolean, removed: boolean) => Promise<void>;
  onCancel: () => void;
  /** A resolving shape created a term (REQ-1387): the list is read again. */
  onTermCreated: () => void;
}) {
  const { t } = useTranslation();
  const viewDomains = useViewDomains();
  const { actingRoles } = useAuth();
  const { tables: allTables } = useTables({ inPage: true });
  // REQ-2382: the pickers offer the tables of business domains only, never a system domain's.
  const tables = useMemo(
    () => allTables.filter((tb) => !isInternalDomain(tb.domainId)),
    [allTables],
  );
  const { relationships } = useRelationships();
  const { tagAssignments } = useTagAssignments();
  // The term's tables as read, and the draft made from the term and them.
  const [read, setRead] = useState<{ termId: number; tables: number[] } | null>(null);
  const [draft, setDraft] = useState<TermDraft | null>(null);
  const [owners, setOwners] = useState<Map<string, ColumnTerm> | null>(null);
  // REQ-2141 (amended 2026-12-05): for each table, whether the term can be its Class, as served.
  const [classTables, setClassTables] = useState<Map<number, ClassTable> | null>(null);
  // REQ-1387: the bound tables the last draft read no samples from.
  const [unsampled, setUnsampled] = useState<string[]>([]);
  const [refused, setRefused] = useState<{ field: Change["field"]; message: string } | null>(null);
  // REQ-2367: the relationship the last Save was refused over; its page of them opens.
  const [refusedEdge, setRefusedEdge] = useState<{ edge: string } | null>(null);
  // A column's move refused over the tags it takes off (REQ-2145): which change, and what it does.
  const [loss, setLoss] = useState<{
    at: number;
    columns: ColumnTagChange[];
    into: string | null;
  } | null>(null);

  const [saving, setSaving] = useState(false);
  const [generating, setGenerating] = useState(false);
  const [edgeTermId, setEdgeTermId] = useState<string | null>(null);
  const [edgeRelType, setEdgeRelType] = useState<string | null>(null);
  const [edgeFlipped, setEdgeFlipped] = useState(false);
  const [expertUserId, setExpertUserId] = useState<string | null>(null);
  const [expertKind, setExpertKind] = useState<string>("expert");

  useEffect(() => {
    let live = true;
    listTermTables(term.id).then(
      (rows) => {
        if (!live) return;
        const ids = rows.map((r) => r.table_id);
        setRead({ termId: term.id, tables: ids });
        // The draft is made once; read again after a refused Save, it keeps what was typed.
        setDraft((d) => d ?? draftOf(term, ids));
      },
      (e: Error) => live && setRefused({ field: "tables", message: e.message }),
    );
    return () => {
      live = false;
    };
  }, [term]);

  useEffect(() => {
    let live = true;
    listClassTables(term.id).then(
      (rows) => live && setClassTables(new Map(rows.map((r) => [r.table_id, r]))),
      (e: Error) => live && setRefused({ field: "tables", message: e.message }),
    );
    return () => {
      live = false;
    };
  }, [term]);

  useEffect(() => {
    if (actingRoles === null) return;
    let live = true;
    columnTerms(actingRoles).then(
      (m) => live && setOwners(m ?? new Map()),
      (e: Error) => live && setRefused({ field: "columns", message: e.message }),
    );
    return () => {
      live = false;
    };
  }, [actingRoles]);

  const optionOf = (id: number) => otherTermOptions.find((o) => o.value === String(id));
  const nameOf = (id: number) => optionOf(id)?.name ?? "";
  // REQ-1591: an edge's other term carries its domains, which tell same-named terms apart
  const domainsOf = (id: number) => optionOf(id)?.domains ?? [];
  const own = useMemo(
    () => new Set(term.refs.map((r) => columnKey(r.table_id, r.column_name))),
    [term.refs],
  );
  const claimOptions = useMemo(() => {
    const out: (Option & { from: ColumnTerm | null })[] = [];
    for (const tb of tables) {
      if (tb.withdrawn) continue;
      for (const c of tb.columns ?? []) {
        const key = columnKey(tb.id, c.columnName);
        if (own.has(key)) continue;
        out.push({
          value: key,
          label: `${tableNameOf(tb)}.${modelColumnName(c)}`,
          from: owners?.get(key) ?? null,
        });
      }
    }
    return out.sort((a, b) => a.label.localeCompare(b.label));
  }, [tables, own, owners]);
  // REQ-1159: every command's declared output columns, and those this term already holds.
  const { columns: commandOutputs } = useCommandOutputColumns();
  const commandColumnOptions = useMemo(() => {
    const keys = new Set(
      (commandOutputs ?? []).map((c) =>
        commandColumnKey({ command_name: c.command, column_name: c.column }),
      ),
    );
    for (const r of term.command_refs) keys.add(commandColumnKey(r));
    return [...keys]
      .map((key) => {
        const ref = commandColumnOf(key);
        return { value: key, label: `${ref.command_name}.${ref.column_name}` };
      })
      .sort((a, b) => a.label.localeCompare(b.label));
  }, [commandOutputs, term.command_refs]);
  const tableOptions = useMemo(
    () =>
      tables
        .filter((tb) => !tb.withdrawn)
        .map((tb) => ({ value: String(tb.id), label: tableNameOf(tb) }))
        .sort((a, b) => a.label.localeCompare(b.label)),
    [tables],
  );

  if (draft === null || read === null)
    return (
      <Text size="sm" c="dimmed">
        {t("common.loading")}
      </Text>
    );

  const set = (patch: Partial<TermDraft>) => setDraft({ ...draft, ...patch });
  // A table's identifiers (tableIdentifiers: its keys and its identifier-tagged columns) and the
  // column of a declared many-to-one relationship, whatever it is named, follow from their table's
  // class: no term claims them, and none moves them. Each is shown by its kind.
  const keys: Map<string, IdentifierKind> = tableIdentifiers(allTables, tagAssignments);
  for (const r of relationships) {
    // A generated one (REQ-2281) is declared by nobody, and the server reads no key from it.
    if (!r.generated && r.cardinality === "many-to-one" && r.viaTableId === null)
      keys.set(columnKey(r.sourceTableId, r.sourceColumn), "key");
  }
  // What the term would be after Save: a class (tables), a property (columns) or a concept.
  const keepsColumns =
    term.refs.some(
      (r) =>
        !keys.has(columnKey(r.table_id, r.column_name)) &&
        draft.moves[columnKey(r.table_id, r.column_name)] === undefined,
    ) ||
    draft.claims.length > 0 ||
    draft.commandColumns.length > 0; // REQ-1159: a command's output column is a column too
  const role = draft.tables.length > 0 ? "class" : keepsColumns ? "property" : "concept";
  // REQ-2141 (amended 2026-12-05): the term can be a table's Class when the table is keyed and
  // every column the term holds is the table's key or a reference to it, as the server answers.
  // A column the draft moves away or releases no longer blocks; a claimed or command column is one
  // more. (Amended 2026-12-07) an attribute column of the term that blocks is released by the
  // pick, so only a key, a claimed or command column, or an unread column holds a table back.
  const refLabels = new Map(
    term.refs.map((r) => [columnKey(r.table_id, r.column_name), servedColumn(r)]),
  );
  const claimLabels = new Map(claimOptions.map((o) => [o.value, o.label]));
  // An identifier column a class claims blocks none of its tables (REQ-2141 amended 2026-12-07).
  const added = [
    ...draft.claims
      .map((c) => columnKey(c.table_id, c.column_name))
      .filter((key) => keys.get(key) !== "identifier")
      .map((key) => claimLabels.get(key) as string),
    ...draft.commandColumns.map((key) => {
      const ref = commandColumnOf(key);
      return `${ref.command_name}.${ref.column_name}`;
    }),
  ];
  const groundOf = (tableId: number) => {
    const found = classTables?.get(tableId);
    if (found === undefined) return null; // a table the server answers nothing of is not offered
    const held = found.blocking
      .map((c) => columnKey(c.table_id, c.column_name))
      .filter((key) => draft.moves[key] === undefined && draft.released[key] === undefined);
    const releases = held.filter((key) => !keys.has(key));
    const blocking = [
      ...held.filter((key) => keys.has(key)).map((key) => refLabels.get(key) as string),
      ...added,
    ];
    return {
      keyed: found.keyed,
      unread: found.unread,
      blocking,
      releases,
      offered: found.keyed && found.unread === 0 && blocking.length === 0,
    };
  };
  type Ground = NonNullable<ReturnType<typeof groundOf>>;
  const whyNot = (g: Ground) =>
    !g.keyed
      ? t("glossaryTab.groundNoKey")
      : g.blocking.length > 0
        ? t("glossaryTab.groundBlocked", { columns: g.blocking.join(", ") })
        : t("glossaryTab.groundBlockedUnread");
  const grounds = new Map(tableOptions.map((o) => [o.value, groundOf(Number(o.value))]));
  // Until the answer is read, no table is offered: the field waits, saying so.
  const groundBlocked =
    draft.tables.length === 0 && ![...grounds.values()].some((g) => g !== null && g.offered);
  // Blocked everywhere: say what blocks the table nearest to being its Class.
  const nearest = [...grounds.values()]
    .filter((g): g is Ground => g !== null && g.keyed)
    .sort((a, b) => a.blocking.length + a.unread - (b.blocking.length + b.unread))[0];
  const groundHint = !groundBlocked
    ? undefined
    : classTables === null
      ? t("common.loading")
      : nearest === undefined
        ? t("glossaryTab.groundNoKeyedTable")
        : whyNot(nearest);
  // The grounded tables as picked: a new pick releases the attribute columns that held it back,
  // and a table taken out of the draft gives back the columns its pick released.
  const pickTables = (ids: number[]) => {
    const released: Record<string, number> = {};
    for (const [key, table] of Object.entries(draft.released))
      if (ids.includes(table)) released[key] = table;
    for (const id of ids) {
      if (draft.tables.includes(id)) continue;
      const g = groundOf(id);
      if (g !== null) for (const key of g.releases) released[key] = id;
    }
    set({ tables: ids, released });
  };
  const releasedRows = term.refs.filter((r) => {
    const key = columnKey(r.table_id, r.column_name);
    return draft.released[key] !== undefined && draft.moves[key] === undefined;
  });
  // REQ-2141 (amended 2026-12-07): an identifier column moves only to a class, and a class claims
  // the identifier column of any table.
  const classOptions = otherTermOptions.filter((o) => classTermIds.has(Number(o.value)));
  const identifierClaims = claimOptions.filter((o) => keys.get(o.value) === "identifier");
  // The claims made of the columns a picker holds, each by its columnKey.
  const claimsOf = (picked: string[]): TermDraft["claims"] =>
    picked.map((key) => {
      const at = key.indexOf(":");
      return {
        table_id: Number(key.slice(0, at)),
        column_name: key.slice(at + 1),
        from: owners?.get(key) ?? null,
      };
    });
  const said = (field: Change["field"]) =>
    refused?.field === field ? (
      <Alert color="red" data-testid={`glossary-edit-refused-${field}`}>
        {refused.message}
      </Alert>
    ) : null;

  /** Save's changes from ``start`` on, the first of them resolved as the reader chose. A move
   * refused over its tags stops Save until the reader says how it goes ahead. */
  const save = async (start = 0, resolve?: TagLossResolution) => {
    setSaving(true);
    setRefused(null);
    let removed = false;
    let done = true;
    const list = changes(term, read.tables, draft);
    try {
      for (let i = start; i < list.length; i++) {
        const change = list[i];
        try {
          const result = await change.run(i === start ? resolve : undefined);
          if (result && result.termRemoved) removed = true;
        } catch (e) {
          if (e instanceof TagLossRefused && change.moveTo !== undefined) {
            setLoss({
              at: i,
              columns: e.columns,
              into:
                change.moveTo === null
                  ? null
                  : change.moveTo === term.id
                    ? draft.name.trim()
                    : nameOf(change.moveTo),
            });
            return;
          }
          setRefused({ field: change.field, message: e instanceof Error ? e.message : String(e) });
          if (change.edge !== undefined) setRefusedEdge({ edge: change.edge });
          done = false;
          break;
        }
      }
    } finally {
      setSaving(false);
    }
    await onSaved(done, removed);
  };
  const resume = (resolve: TagLossResolution) => {
    const at = (loss as { at: number }).at;
    setLoss(null);
    void save(at, resolve);
  };

  const generate = async () => {
    setGenerating(true);
    setUnsampled([]);
    try {
      const { definition: text, tables_without_samples } = await generateGlossaryDefinition(
        term.id,
        viewDomains,
      );
      if (text) set({ definition: text });
      setUnsampled(tables_without_samples);
    } catch (e) {
      setRefused({ field: "fields", message: e instanceof Error ? e.message : String(e) });
    } finally {
      setGenerating(false);
    }
  };

  // The relationships editor changes the draft, not the server.
  const shown: GlossaryTermDetail = { ...term, edges_out: draft.edgesOut, edges_in: draft.edgesIn };
  // ``name``: a term the options do not hold yet, one a resolving shape just created (REQ-1387).
  const addEdge = async (from: number, to: number, rel: GlossaryRelType, name?: string) =>
    setDraft((d) =>
      d === null
        ? d
        : from === term.id
          ? {
              ...d,
              edgesOut: [
                ...d.edgesOut,
                { term_id: to, rel_type: rel, name: name ?? nameOf(to), domains: domainsOf(to) },
              ],
            }
          : {
              ...d,
              edgesIn: [
                ...d.edgesIn,
                {
                  term_id: from,
                  rel_type: rel,
                  name: name ?? nameOf(from),
                  domains: domainsOf(from),
                },
              ],
            },
    );
  const removeEdge = async (from: number, to: number, rel: GlossaryRelType) =>
    setDraft((d) =>
      d === null
        ? d
        : from === term.id
          ? { ...d, edgesOut: d.edgesOut.filter((e) => !(e.term_id === to && e.rel_type === rel)) }
          : { ...d, edgesIn: d.edgesIn.filter((e) => !(e.term_id === from && e.rel_type === rel)) },
    );
  const retypeEdge = async (
    from: number,
    to: number,
    rel: GlossaryRelType,
    next: GlossaryRelType,
  ) =>
    setDraft((d) => {
      if (d === null) return d;
      const swap = (other: number) => (e: GlossaryEdge) =>
        e.term_id === other && e.rel_type === rel
          ? // REQ-2281 rule 3: the alias stays only while the new type takes one.
            { ...e, rel_type: next, alias: ALIASED_EDGE_TYPES.includes(next) ? e.alias : null }
          : e;
      return from === term.id
        ? { ...d, edgesOut: d.edgesOut.map(swap(to)) }
        : { ...d, edgesIn: d.edgesIn.map(swap(from)) };
    });
  // REQ-2281 rule 3: a PART_OF or RELATED_TO edge's alias, drafted like its type.
  const aliasEdge = async (from: number, to: number, rel: GlossaryRelType, alias: string | null) =>
    setDraft((d) => {
      if (d === null) return d;
      const named = (other: number) => (e: GlossaryEdge) =>
        e.term_id === other && e.rel_type === rel ? { ...e, alias } : e;
      return from === term.id
        ? { ...d, edgesOut: d.edgesOut.map(named(to)) }
        : { ...d, edgesIn: d.edgesIn.map(named(from)) };
    });

  return (
    <PanelBody data-testid="glossary-edit-form">
      <FormLayout>
        <FormField size="medium">
          <TextInput
            label={t("glossaryTab.nameLabel")}
            value={draft.name}
            onChange={(e) => set({ name: e.currentTarget.value })}
            data-testid="glossary-name-input"
          />
        </FormField>
        <FormField size="long">
          <Stack gap={2} data-testid="glossary-definition-input">
            <Text size="sm" fw={500}>
              {t("glossaryTab.definitionLabel")}
            </Text>
            <DescriptionField
              value={draft.definition}
              onChange={(definition) => set({ definition })}
              placeholder={t("glossaryTab.definitionLabel")}
              rows={2}
              generating={generating}
              onGenerate={() => void generate()}
            />
            {unsampled.length > 0 && (
              <Alert color="yellow" data-testid="glossary-definition-unsampled">
                {t("glossaryTab.tablesWithoutSamples", { tables: unsampled.join(", ") })}
              </Alert>
            )}
          </Stack>
        </FormField>
        <FormField size="long">
          <Stack gap={2} data-testid="glossary-calculation-method-input">
            <Text size="sm" fw={500}>
              {t("glossaryTab.calculationMethodLabel")}
            </Text>
            <DescriptionField
              value={draft.calculationMethod}
              onChange={(calculationMethod) => set({ calculationMethod })}
              placeholder={t("glossaryTab.calculationMethodPlaceholder")}
              rows={2}
            />
          </Stack>
        </FormField>
        {domainsEnabled && term.is_abstract && (
          <FormField size="medium">
            <MultiSelect
              label={t("glossaryTab.domainsLabel")}
              data={domainOptions}
              value={draft.domains}
              onChange={(domains) => set({ domains })}
              searchable
              data-testid="glossary-domains-input"
            />
          </FormField>
        )}
      </FormLayout>
      {said("fields")}

      {/* What follows from the term's columns, tables and relationships: shown, with why. */}
      <DetailFields
        testId="glossary-derived-fields"
        fields={[
          ...(domainsEnabled && !term.is_abstract
            ? [
                {
                  label: t("glossaryTab.domainsLabel"),
                  value: (
                    <Stack gap={0}>
                      <span>
                        {term.domains.length
                          ? term.domains.join(", ")
                          : t("glossaryTab.enterpriseDomainLabel")}
                      </span>
                      <Text size="xs" c="dimmed">
                        {t("glossaryTab.domainsDerived")}
                      </Text>
                    </Stack>
                  ),
                },
              ]
            : []),
          {
            label: t("glossaryTab.roleLabel"),
            value: <TermRoleBadge term={term} testId="glossary-detail-role" />,
          },
          {
            // Changed by Deprecate, Retire and Restore, each with a reason, not here.
            label: t("glossaryTab.statusLabel"),
            value: <TermStatusBadge status={term.status} testId="glossary-edit-status" />,
          },
        ]}
      />
      <Text size="xs" c="dimmed" data-testid="glossary-derived-reason">
        {t("glossaryTab.derivedReason")}
      </Text>

      <Title order={5}>{t("glossaryTab.refsTitle")}</Title>
      {term.refs.length > 0 && (
        <Table data-testid="glossary-edit-refs">
          <Table.Tbody>
            {term.refs.map((ref) => {
              const key = columnKey(ref.table_id, ref.column_name);
              const to = draft.moves[key];
              const kind = keys.get(key);
              const held = kind === undefined ? null : heldKind(kind, ref.table_id, read.tables);
              return (
                <Table.Tr key={key} data-testid={`glossary-ref-${ref.table_id}-${ref.column_name}`}>
                  <Table.Td>{servedColumn(ref)}</Table.Td>
                  <Table.Td>
                    {held !== null && (
                      <Text size="xs" c="dimmed" data-testid={`glossary-key-ref-${key}`}>
                        {t(HELD_LABEL[held])}
                      </Text>
                    )}
                  </Table.Td>
                  <Table.Td>
                    {held !== "key" && (
                      <Select
                        size="xs"
                        data={held === null ? otherTermOptions : classOptions}
                        value={to === undefined ? null : String(to)}
                        placeholder={t("glossaryTab.moveToPlaceholder")}
                        onChange={(v) => {
                          const moves = { ...draft.moves };
                          if (v === null) delete moves[key];
                          else moves[key] = Number(v);
                          set({ moves });
                        }}
                        searchable
                        clearable
                        aria-label={t("glossaryTab.colMove")}
                        data-testid={`glossary-move-select-${ref.table_id}-${ref.column_name}`}
                      />
                    )}
                  </Table.Td>
                </Table.Tr>
              );
            })}
          </Table.Tbody>
        </Table>
      )}
      {role === "class" ? (
        <>
          <Text size="xs" c="dimmed" data-testid="glossary-class-keys">
            {t("glossaryTab.classKeys")}
          </Text>
          <FormLayout>
            <FormField
              size="long"
              docs="ontology/#identifier-columns-a-class-claims"
              help={t("glossaryTab.claimIdentifiersHint")}
            >
              <MultiSelect
                label={t("glossaryTab.claimIdentifiers")}
                data={identifierClaims.map((o) => ({ value: o.value, label: o.label }))}
                value={draft.claims.map((c) => columnKey(c.table_id, c.column_name))}
                onChange={(picked) => set({ claims: claimsOf(picked) })}
                renderOption={({ option }) => {
                  const tableId = Number(option.value.slice(0, option.value.indexOf(":")));
                  return (
                    <Stack gap={0}>
                      <span>{option.label}</span>
                      <Text size="xs" c="dimmed">
                        {t(HELD_LABEL[heldKind("identifier", tableId, draft.tables)])}
                      </Text>
                    </Stack>
                  );
                }}
                searchable
                clearable
                data-testid="glossary-claim-identifiers"
              />
            </FormField>
          </FormLayout>
        </>
      ) : (
        <FormLayout>
          <FormField size="long" hint={t("glossaryTab.claimHint")}>
            <MultiSelect
              label={t("glossaryTab.claimColumns")}
              data={claimOptions.map((o) => ({
                value: o.value,
                label: o.label,
                disabled: keys.has(o.value),
              }))}
              value={draft.claims.map((c) => columnKey(c.table_id, c.column_name))}
              onChange={(picked) => set({ claims: claimsOf(picked) })}
              renderOption={({ option }) => {
                const from = claimOptions.find((o) => o.value === option.value)?.from;
                return (
                  <Stack gap={0}>
                    <span>{option.label}</span>
                    {keys.has(option.value) ? (
                      <Text size="xs" c="dimmed">
                        {t("glossaryTab.keyColumnClaim")}
                      </Text>
                    ) : (
                      from && (
                        <Text size="xs" c="dimmed">
                          {from.draft
                            ? t("glossaryTab.claimFromDraft", { term: from.name })
                            : t("glossaryTab.claimFrom", { term: from.name })}
                        </Text>
                      )
                    )}
                  </Stack>
                );
              }}
              searchable
              data-testid="glossary-claim-columns"
            />
          </FormField>
        </FormLayout>
      )}
      {/* REQ-1159 (amended 2026-11-25): a command's output column means a term as a table's does. */}
      {role !== "class" && (
        <FormLayout>
          <FormField size="long" hint={t("glossaryTab.commandColumnsHint")}>
            <MultiSelect
              label={t("glossaryTab.commandColumns")}
              data={commandColumnOptions}
              value={draft.commandColumns}
              onChange={(keys) => set({ commandColumns: keys })}
              searchable
              clearable
              data-testid="glossary-command-columns"
            />
          </FormField>
        </FormLayout>
      )}
      {said("columns")}

      <Title order={5}>{t("glossaryTab.groundedTablesTitle")}</Title>
      <FormLayout>
        <FormField size="long" hint={groundHint}>
          <MultiSelect
            aria-label={t("glossaryTab.groundedTablesTitle")}
            data={tableOptions.map((o) => {
              const g = grounds.get(o.value);
              return {
                ...o,
                disabled: !draft.tables.includes(Number(o.value)) && !(g && g.offered),
              };
            })}
            value={draft.tables.map(String)}
            onChange={(ids) => pickTables(ids.map(Number))}
            disabled={groundBlocked}
            renderOption={({ option }) => {
              const g = grounds.get(option.value);
              return (
                <Stack gap={0}>
                  <Text size="sm">{option.label}</Text>
                  {g && !g.offered && !draft.tables.includes(Number(option.value)) && (
                    <Text size="xs" c="dimmed">
                      {whyNot(g)}
                    </Text>
                  )}
                  {g && g.offered && g.releases.length > 0 && (
                    <Text size="xs" c="dimmed">
                      {t("glossaryTab.groundReleases", {
                        columns: g.releases.map((key) => refLabels.get(key)).join(", "),
                      })}
                    </Text>
                  )}
                </Stack>
              );
            }}
            searchable
            clearable
            placeholder={t("glossaryTab.groundedTablesPlaceholder")}
            data-testid="glossary-grounded-tables-select"
          />
        </FormField>
      </FormLayout>
      {releasedRows.length > 0 && (
        <Alert color="yellow" data-testid="glossary-released-columns">
          <Stack gap={2}>
            <Text size="sm">{t("glossaryTab.releasedColumns")}</Text>
            {releasedRows.map((r) => (
              <Text
                size="sm"
                key={columnKey(r.table_id, r.column_name)}
                data-testid={`glossary-released-${r.table_id}-${r.column_name}`}
              >
                {refLabels.get(columnKey(r.table_id, r.column_name))}
              </Text>
            ))}
          </Stack>
        </Alert>
      )}
      {/* REQ-2144: what binding each table chosen here changes, seen before Save. */}
      {read !== null &&
        read.termId === term.id &&
        draft.tables
          .filter((id) => !read.tables.includes(id))
          .map((id) => (
            <Box key={id} data-testid={`glossary-bind-impact-${id}`}>
              <Stack gap={2}>
                <Text size="xs" fw={500}>
                  {t("glossaryTab.impactTitle_bind", {
                    term: `${term.name} → ${tableOptions.find((o) => o.value === String(id))?.label ?? id}`,
                  })}
                </Text>
                <TermImpactPreview termId={term.id} action="bind" extra={{ table_id: id }} />
              </Stack>
            </Box>
          ))}
      {said("tables")}

      <Title order={5}>{t("glossaryTab.relationshipsTitle")}</Title>
      <GlossaryRelationships
        detail={shown}
        canEdit
        relEditMode
        relTypeOptions={relTypeOptions}
        otherTermOptions={otherTermOptions}
        edgeTermId={edgeTermId}
        setEdgeTermId={setEdgeTermId}
        edgeRelType={edgeRelType}
        setEdgeRelType={setEdgeRelType}
        edgeFlipped={edgeFlipped}
        setEdgeFlipped={setEdgeFlipped}
        navigateToTerm={navigateToTerm}
        act={async (fn) => {
          await fn();
          setEdgeTermId(null);
          setEdgeRelType(null);
        }}
        relLabel={relLabel}
        t={t}
        retypeGlossaryEdge={retypeEdge}
        removeGlossaryEdge={removeEdge}
        addGlossaryEdge={addEdge}
        setGlossaryEdgeAlias={aliasEdge}
        refusedEdge={refusedEdge}
        newTerm={{ domainOptions, domainsEnabled, onCreated: onTermCreated }}
      />
      {said("relationships")}

      <Title order={5}>{t("glossaryTab.expertsTitle")}</Title>
      <Box>
        <Stack gap={4}>
          {draft.experts.map((expert) => (
            <Group key={expert.user_id} gap="xs" data-testid={`glossary-expert-${expert.user_id}`}>
              <Text size="sm">{expert.user_id}</Text>
              <Badge size="sm" variant="light">
                {t(`glossaryTab.kind_${expert.kind}`)}
              </Badge>
              <ActionIcon
                variant="subtle"
                color="red"
                size="sm"
                aria-label={t("glossaryTab.removeExpert")}
                onClick={() =>
                  set({ experts: draft.experts.filter((e) => e.user_id !== expert.user_id) })
                }
              >
                <Trash2 size={13} />
              </ActionIcon>
            </Group>
          ))}
        </Stack>
      </Box>
      <FormLayout>
        <FieldGroup row>
          <FormField size="medium">
            <Select
              label={t("glossaryTab.expertUserLabel")}
              placeholder={t("glossaryTab.expertUserPlaceholder")}
              data={memberOptions.filter((m) => !draft.experts.some((e) => e.user_id === m.value))}
              value={expertUserId}
              onChange={setExpertUserId}
              searchable
              data-testid="glossary-expert-user-input"
            />
          </FormField>
          <FormField size="short">
            <Select
              label={t("glossaryTab.expertKindLabel")}
              data={kindOptions}
              value={expertKind}
              onChange={(v) => v && setExpertKind(v)}
              allowDeselect={false}
              data-testid="glossary-expert-kind-select"
            />
          </FormField>
          <Button
            variant="default"
            disabled={!expertUserId}
            onClick={() => {
              set({
                experts: [
                  ...draft.experts,
                  { user_id: expertUserId as string, kind: expertKind as GlossaryExpertKind },
                ],
              });
              setExpertUserId(null);
            }}
            data-testid="glossary-expert-add-btn"
          >
            {t("glossaryTab.addExpert")}
          </Button>
        </FieldGroup>
      </FormLayout>
      {said("experts")}

      <FormLayout>
        {/* Save and Cancel in the panel's head beside the term's name, as on the Tables panel. */}
        <FormFooter
          panel
          onSave={() => save()}
          onCancel={onCancel}
          saving={saving}
          saveProps={{ disabled: !draft.name.trim(), "data-testid": "glossary-edit-save" }}
          cancelProps={{ "data-testid": "glossary-edit-cancel" }}
        />
      </FormLayout>
      {loss && (
        <ModalLayout
          opened
          onClose={() => setLoss(null)}
          title={tagLossTitle(t, loss.columns, loss.into)}
        >
          <TagLossSummary
            columns={loss.columns}
            into={loss.into}
            saving={saving}
            onMove={(confirm_tag_loss) => resume({ confirm_tag_loss })}
            onCarry={() => resume({ carry_tags: true })}
            onCancel={() => {
              // What Save changed before the refused move stands: the term is read again.
              setLoss(null);
              void onSaved(false, false);
            }}
          />
        </ModalLayout>
      )}
    </PanelBody>
  );
}
