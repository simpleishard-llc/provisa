// Copyright (c) 2026 Kenneth Stott
// Canary: 58323c9c-1cfb-441b-8c94-cee9cf226d27
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A term's edit form, as a draft: every field the curator can change, held until Save. Save is the
// list of changes between the term as read and the draft, made through the glossary's own calls
// in a fixed order; Cancel drops the draft. A change the server refuses stops the rest, so what
// was made before it is kept and the draft still holds what was not.

import {
  addGlossaryEdge,
  addGlossaryExpert,
  groundCommandColumn,
  groundTermTable,
  moveGlossaryRef,
  removeGlossaryEdge,
  removeGlossaryExpert,
  retypeGlossaryEdge,
  setGlossaryEdgeAlias,
  ALIASED_EDGE_TYPES,
  ungroundCommandColumn,
  ungroundTermTable,
  updateGlossaryTerm,
  type CommandColumnRef,
  type GlossaryEdge,
  type TagLossResolution,
  type GlossaryExpert,
  type GlossaryTermDetail,
} from "../../api/glossary";
import { columnKey, type ColumnTerm } from "./claimColumns";

/** REQ-1159: a command's output column as the draft holds it, one string per column. */
export const commandColumnKey = (ref: CommandColumnRef): string =>
  JSON.stringify([ref.command_name, ref.column_name]);

export function commandColumnOf(key: string): CommandColumnRef {
  const [command_name, column_name] = JSON.parse(key) as [string, string];
  return { command_name, column_name };
}

/** A column claimed for the term: its ref moves here on Save. */
export interface Claim {
  table_id: number;
  column_name: string;
  /** The term the column is now, if any. */
  from: ColumnTerm | null;
}

export interface TermDraft {
  name: string;
  definition: string;
  /** REQ-2243: the term's calculation method. */
  calculationMethod: string;
  /** Declared domains: a concept's only; a rooted term's come from its columns. */
  domains: string[];
  /** A column of the term moved to another term: its key, and the term it moves to. */
  moves: Record<string, number>;
  /** REQ-2141 (amended 2026-12-07): a column of the term released by a table picked as its Class:
   * its key, and the table whose pick releases it. It leaves the term on Save, held by no term,
   * unless it is moved instead; un-picking the table restores it. */
  released: Record<string, number>;
  claims: Claim[];
  /** The tables the term is grounded in. */
  tables: number[];
  /** REQ-1159: the commands' output columns the term is the meaning of (commandColumnKey). */
  commandColumns: string[];
  edgesOut: GlossaryEdge[];
  edgesIn: GlossaryEdge[];
  experts: GlossaryExpert[];
}

export function draftOf(term: GlossaryTermDetail, tables: number[]): TermDraft {
  return {
    name: term.name,
    definition: term.definition ?? "",
    calculationMethod: term.calculation_method ?? "",
    domains: [...term.domains],
    moves: {},
    released: {},
    claims: [],
    tables: [...tables],
    commandColumns: term.command_refs.map(commandColumnKey),
    edgesOut: [...term.edges_out],
    edgesIn: [...term.edges_in],
    experts: [...term.experts],
  };
}

/** One change Save makes, named by the field it changes so a refusal is said beside it. A column's
 * move names the term it moves to, and goes ahead over the tags it takes off (REQ-2145) as the
 * reader resolves them. */
export interface Change {
  field: "fields" | "columns" | "tables" | "relationships" | "experts";
  run: (resolve?: TagLossResolution) => Promise<{ termRemoved?: boolean } | void>;
  /** The term the change moves columns to; null when it releases them to no term. */
  moveTo?: number | null;
  /** The relationship the change writes (`edgeKey`), where it is still in the draft. */
  edge?: string;
}

/** A term edge's identity: its two terms and its type. */
export const edgeKey = (from: number, to: number, rel: string) => `${from}>${to}:${rel}`;

/** What Save does to make ``term`` (grounded in ``tables``) the draft, in order. */
export function changes(term: GlossaryTermDetail, tables: number[], draft: TermDraft): Change[] {
  const out: Change[] = [];
  const patch: Parameters<typeof updateGlossaryTerm>[1] = {};
  if (draft.name.trim() !== term.name) patch.name = draft.name.trim();
  if (draft.definition !== (term.definition ?? "")) patch.definition = draft.definition;
  if (draft.calculationMethod !== (term.calculation_method ?? ""))
    patch.calculation_method = draft.calculationMethod.trim() ? draft.calculationMethod : null;
  const sameDomains =
    draft.domains.length === term.domains.length &&
    draft.domains.every((d) => term.domains.includes(d));
  if (term.is_abstract && !sameDomains) patch.domains = draft.domains;
  if (Object.keys(patch).length > 0)
    out.push({ field: "fields", run: () => updateGlossaryTerm(term.id, patch) });

  for (const ref of term.refs) {
    const to = draft.moves[columnKey(ref.table_id, ref.column_name)];
    if (to === undefined) continue;
    out.push({
      field: "columns",
      moveTo: to,
      run: async (resolve) => {
        const moved = await moveGlossaryRef({
          table_id: ref.table_id,
          column_name: ref.column_name,
          to_term_id: to,
          ...resolve,
        });
        return { termRemoved: moved.source_term_removed };
      },
    });
  }

  for (const id of draft.tables) {
    if (tables.includes(id)) continue;
    // REQ-2141 (amended 2026-12-07): the columns this pick releases, but those moved instead.
    const release = term.refs
      .filter((r) => {
        const key = columnKey(r.table_id, r.column_name);
        return draft.released[key] === id && draft.moves[key] === undefined;
      })
      .map((r) => ({ table_id: r.table_id, column_name: r.column_name }));
    out.push(
      release.length > 0
        ? {
            field: "tables",
            moveTo: null,
            run: (resolve) => groundTermTable(term.id, id, release, resolve),
          }
        : { field: "tables", run: () => groundTermTable(term.id, id) },
    );
  }
  for (const id of tables)
    if (!draft.tables.includes(id))
      out.push({ field: "tables", run: () => ungroundTermTable(term.id, id) });
  // After the groundings: a claimed identifier column is taken only by a term that is a class
  // (REQ-2141 amended 2026-12-07), and an attribute column only by one that is not.
  for (const c of draft.claims)
    out.push({
      field: "columns",
      moveTo: term.id,
      run: async (resolve) => {
        await moveGlossaryRef({
          table_id: c.table_id,
          column_name: c.column_name,
          to_term_id: term.id,
          ...resolve,
        });
      },
    });

  const held = term.command_refs.map(commandColumnKey);
  for (const key of draft.commandColumns)
    if (!held.includes(key))
      out.push({ field: "columns", run: () => groundCommandColumn(term.id, commandColumnOf(key)) });
  for (const key of held)
    if (!draft.commandColumns.includes(key))
      out.push({ field: "columns", run: () => ungroundCommandColumn(commandColumnOf(key)) });

  const edges = (outgoing: GlossaryEdge[], incoming: GlossaryEdge[]) =>
    new Map([
      ...outgoing.map(
        (e) => [edgeKey(term.id, e.term_id, e.rel_type), [term.id, e.term_id, e.rel_type]] as const,
      ),
      ...incoming.map(
        (e) => [edgeKey(e.term_id, term.id, e.rel_type), [e.term_id, term.id, e.rel_type]] as const,
      ),
    ]);
  const was = edges(term.edges_out, term.edges_in);
  const now = edges(draft.edgesOut, draft.edgesIn);
  const gone = [...was].filter(([k]) => !now.has(k)).map(([, e]) => e);
  const added = [...now].filter(([k]) => !was.has(k)).map(([, e]) => e);
  // REQ-2281 rule 3: each edge's alias, as stored and as drafted, by its key.
  const aliases = (outgoing: GlossaryEdge[], incoming: GlossaryEdge[]) =>
    new Map([
      ...outgoing.map((e) => [edgeKey(term.id, e.term_id, e.rel_type), e.alias ?? null] as const),
      ...incoming.map((e) => [edgeKey(e.term_id, term.id, e.rel_type), e.alias ?? null] as const),
    ]);
  const wasAlias = aliases(term.edges_out, term.edges_in);
  const nowAlias = aliases(draft.edgesOut, draft.edgesIn);
  // The alias the server holds once the edges are added, retyped and removed: a kept edge's own;
  // a retyped edge's old one while its new type takes one (the server carries it); an added
  // edge's drafted one.
  const stored = new Map(
    [...now.keys()].filter((k) => was.has(k)).map((k) => [k, wasAlias.get(k) ?? null] as const),
  );
  // An edge between the same two terms whose type changed is retyped, not removed and re-added.
  for (const [from, to, rel] of gone) {
    const i = added.findIndex(([f, t]) => f === from && t === to);
    if (i >= 0) {
      const next = added.splice(i, 1)[0][2];
      const carried = ALIASED_EDGE_TYPES.includes(next)
        ? (wasAlias.get(edgeKey(from, to, rel)) ?? null)
        : null;
      stored.set(edgeKey(from, to, next), carried);
      out.push({
        field: "relationships",
        edge: edgeKey(from, to, next),
        run: () => retypeGlossaryEdge(from, to, rel, next),
      });
    } else out.push({ field: "relationships", run: () => removeGlossaryEdge(from, to, rel) });
  }
  for (const [from, to, rel] of added) {
    const alias = nowAlias.get(edgeKey(from, to, rel)) ?? null;
    stored.set(edgeKey(from, to, rel), alias);
    out.push({
      field: "relationships",
      edge: edgeKey(from, to, rel),
      run: () => addGlossaryEdge(from, to, rel, alias),
    });
  }
  for (const [key, [from, to, rel]] of now) {
    const alias = nowAlias.get(key) ?? null;
    if (alias !== (stored.get(key) ?? null))
      out.push({
        field: "relationships",
        edge: key,
        run: () => setGlossaryEdgeAlias(from, to, rel, alias),
      });
  }

  for (const e of term.experts)
    if (!draft.experts.some((d) => d.user_id === e.user_id && d.kind === e.kind))
      out.push({ field: "experts", run: () => removeGlossaryExpert(term.id, e.user_id) });
  for (const e of draft.experts)
    if (!term.experts.some((d) => d.user_id === e.user_id && d.kind === e.kind))
      out.push({ field: "experts", run: () => addGlossaryExpert(term.id, e.user_id, e.kind) });
  return out;
}
