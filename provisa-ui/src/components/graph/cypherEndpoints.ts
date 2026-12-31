// Copyright (c) 2026 Kenneth Stott
// Canary: 3f8b1d62-a9e4-4c75-8d02-6e1b7a9c4f58
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2135: a Cypher result whose query has nodes with no label is given its labels from the schema
// before anything joins it: one MATCH per label pair its relationships join within the selected
// domains, unioned, each returning its endpoints. A drop then joins the dropped label from those
// labelled nodes, and Show children reads a node's children the same way. The query this reads is
// one MATCH of a chain of nodes and relationships, then an optional WHERE, a RETURN and its paging;
// a node with no label in any other shape names nothing to label it by.

import type { DropNotice } from "./graph-model";
import type { SchemaRel } from "./graph-schema-types";
import { labelsRead, pathThrough, type PathScope } from "./dropPath";

/** Stands where a query's text says nothing of its clauses: neither a word nor a space. */
const SAID = "\u00b7";
const NOT_CODE = /\/\/[^\n]*|\/\*[\s\S]*?\*\/|'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*"|`[^`]*`/g;

/** ``query``, its comments blanked and its strings and quoted names replaced by as many SAID: what
 * is found in it stands where the query has it. */
function codeOf(query: string): string {
  return query.replace(NOT_CODE, (m) => (m.startsWith("/") ? " " : SAID).repeat(m.length));
}

/** ``code`` with what stands inside each bracket of ``open`` replaced by SAID, but for the statement
 * a CALL { ... } runs where ``calls`` keeps it. */
function outside(code: string, open: string, calls = false): string {
  const hiding: boolean[] = [];
  let out = "";
  for (const c of code) {
    if (")]}".includes(c)) hiding.pop();
    out += hiding.includes(true) ? SAID : c;
    if ("([{".includes(c))
      hiding.push(open.includes(c) && !(calls && /\bCALL\s*(\([^()]*\)\s*)?\{$/i.test(out)));
  }
  return out;
}

/** Where the clauses of ``query`` stand: its text outside every string, comment and bracket. */
const clausesOf = (query: string): string => outside(codeOf(query), "([{");

/** The text a node pattern of ``query``'s own may stand in: none of a subquery's or a list's. */
export const patternsOf = (query: string): string => outside(codeOf(query), "[{", true);

/** ``words`` as a clause: never a property (n.set), a label (:Set), a parameter ($limit), part of a
 * procedure's name (apoc.create.vNode), nor the WITH of STARTS WITH. */
const clause = (words: string): RegExp =>
  new RegExp(String.raw`(?<![.:|$\w]|\b(?:STARTS|ENDS)\s+)(?:${words})\b`, "gi");

/** Whether ``query`` may change what it reads, so that a part of it repeated would do so twice. A
 * procedure (CALL) may. */
export const mayWrite = (query: string): boolean =>
  clause("CREATE|MERGE|SET|DELETE|REMOVE|FOREACH|CALL").test(clausesOf(query));

/** ``query``'s UNION branches and the words joining them; one branch for a query with none. */
export function branchesOf(query: string): { branches: string[]; joins: string[] } {
  const branches: string[] = [];
  const joins: string[] = [];
  let from = 0;
  for (const m of clausesOf(query).matchAll(clause(String.raw`UNION(?:\s+ALL)?`))) {
    branches.push(query.slice(from, m.index).trim());
    joins.push(m[0]);
    from = m.index + m[0].length;
  }
  return { branches: [...branches, query.slice(from).trim()], joins };
}

/** A query's last RETURN: the text ``before`` it, its ``own`` projection and its ``paging`` (its
 * ORDER BY, SKIP and LIMIT). Null for a query with none. */
export function lastReturn(query: string): { before: string; own: string; paging: string } | null {
  const clauses = clausesOf(query).replace(/[\s;]+$/, "");
  const last = [...clauses.matchAll(clause("RETURN"))].pop();
  if (last === undefined) return null;
  const start = last.index + last[0].length;
  const said = clauses.slice(start);
  const at = said.search(/\s(ORDER\s+BY|SKIP|LIMIT)\s/i);
  const own = at < 0 ? said : said.slice(0, at).trimEnd();
  return {
    before: query.slice(0, last.index).trimEnd(),
    own: query.slice(start, start + own.length).trim(),
    paging: at < 0 ? "" : query.slice(start + at, clauses.length).trim(),
  };
}

/** The LIMIT of ``paging`` (a ``lastReturn``'s), without its ORDER BY and SKIP; "" for none. */
export function limitOf(paging: string): string {
  const at = clausesOf(paging).search(clause("LIMIT"));
  return at < 0 ? "" : paging.slice(at).trim();
}

/** The items of a projection, its DISTINCT left off. */
export function itemsOf(own: string): string[] {
  const clauses = clausesOf(own);
  const items: string[] = [];
  let from = /^DISTINCT\s/i.exec(own)?.[0].length ?? 0;
  for (const m of clauses.matchAll(/,|$/g)) {
    items.push(own.slice(from, m.index).trim());
    from = m.index + 1;
  }
  return items;
}

interface WrittenNode {
  variable: string;
  label: string | null;
  properties: string;
}

interface WrittenRel {
  variable: string;
  type: string | null;
  properties: string;
  /** "out" for -[]->, "in" for <-[]-, "both" for -[]-. */
  direction: "out" | "in" | "both";
}

interface Chain {
  nodes: WrittenNode[];
  rels: WrittenRel[];
  /** The query after the pattern: its WHERE, RETURN and paging. */
  rest: string;
}

const NODE = /\(\s*(\w*)\s*((?::\w+)*)\s*(\{[^}]*\})?\s*\)/y;
const REL = /\s*(<)?-\[\s*(\w*)\s*(?::(\w+))?\s*(\{[^}]*\})?\s*\]-(>)?\s*/y;

/** ``query`` as one MATCH of a chain, or null where it is any other shape. */
function chainOf(query: string): Chain | null {
  const q = codeOf(query);
  const head = /^\s*MATCH\s+/i.exec(q);
  if (!head) return null;
  if (
    clause("MATCH|WITH|UNION|UNWIND|CALL|CREATE|MERGE|SET|DELETE|REMOVE|FOREACH").test(
      clausesOf(query).slice(head[0].length),
    )
  )
    return null;
  /** The property map of a pattern matched at ``at``, as the query writes it. */
  const properties = (m: RegExpExecArray): string => {
    const open = m[0].indexOf("{");
    return open < 0 ? "" : query.slice(m.index + open, m.index + m[0].lastIndexOf("}") + 1);
  };
  const nodes: WrittenNode[] = [];
  const rels: WrittenRel[] = [];
  let at = head[0].length;
  const node = (): boolean => {
    NODE.lastIndex = at;
    const m = NODE.exec(q);
    if (!m) return false;
    nodes.push({ variable: m[1], label: m[2] ? m[2].slice(1) : null, properties: properties(m) });
    at = NODE.lastIndex;
    return true;
  };
  if (!node()) return null;
  for (;;) {
    REL.lastIndex = at;
    const m = REL.exec(q);
    if (!m) break;
    if (m[1] && m[5]) return null;
    rels.push({
      variable: m[2],
      type: m[3] ?? null,
      properties: properties(m),
      direction: m[1] ? "in" : m[5] ? "out" : "both",
    });
    at = REL.lastIndex;
    if (!node()) return null;
  }
  if (!/^\s*(WHERE|RETURN)\b/i.test(q.slice(at))) return null;
  return { nodes, rels, rest: query.slice(at).trim() };
}

/** One labelling of a chain: a label per node, a relationship type per hop. */
interface Labelling {
  labels: string[];
  types: string[];
}

export type LabelledEndpoints =
  { branches: string[]; notices: DropNotice[] } | { refused: DropNotice };

/**
 * ``query`` with its unlabelled nodes given their labels from ``schemaRels``: one branch per label
 * pair (per labelling of the chain) within ``scope``, each a MATCH of the labelled chain returning
 * its endpoints. A label several domains have is read from each, as the server reads it, so it too
 * is a branch per domain, its rows kept whatever joins them. A label of ``parameterized`` labels
 * nothing: its table takes arguments to read. Null where ``query`` is no single MATCH of a chain, or
 * names the one label of every node it writes.
 *
 * A node within the chain that neither it nor its relationships are named by the query is no part of
 * its result: it is labelled, and still neither named nor returned.
 */
export function labelEndpoints(
  query: string,
  schemaRels: readonly SchemaRel[],
  parameterized: ReadonlySet<string>,
  scope: PathScope,
): LabelledEndpoints | null {
  const chain = chainOf(query);
  if (chain === null) return null;
  /** The labels each node is read as; null for one with no label. */
  const read = chain.nodes.map((n) =>
    n.label === null ? null : labelsRead(n.label, scope.nodeLabels),
  );
  if (read.every((labels) => labels?.length === 1)) return null;
  const unlabelled = read.includes(null);
  if (unlabelled && chain.rels.length === 0)
    return { refused: { key: "graphFrame.cypherDropNoLabel" } };
  const allowed = pathThrough(
    scope,
    read.flatMap((labels) => (labels?.length === 1 ? labels : [])),
  );
  /** The labels node ``i`` may be given. */
  const given = read.map(
    (labels) =>
      new Set(
        labels?.length === 1
          ? labels
          : [...(labels ?? allowed)].filter((l) => !parameterized.has(l)),
      ),
  );

  /** Every labelling of the chain from hop ``i`` on, its node ``i`` labelled ``label``. */
  const from = (i: number, label: string): Labelling[] => {
    if (i === chain.rels.length) return [{ labels: [label], types: [] }];
    const rel = chain.rels[i];
    const seen = new Set<string>();
    const steps = schemaRels.flatMap((r) => {
      if (rel.type !== null && r.type !== rel.type) return [];
      const ways: string[] = [];
      if (rel.direction !== "in" && r.source === label) ways.push(r.target);
      if (rel.direction !== "out" && r.target === label && r.source !== r.target)
        ways.push(r.source);
      return ways
        .filter((other) => given[i + 1].has(other))
        .flatMap((other) => {
          // A join declared from both ends is one pair, not two (SUBMITTED and SUBMITTED_BY).
          const key = `${rel.type === null ? r.join : r.type} ${other}`;
          if (seen.has(key)) return [];
          seen.add(key);
          return [{ type: r.type, other }];
        });
    });
    return steps.flatMap(({ type, other }) =>
      from(i + 1, other).map((rest) => ({
        labels: [label, ...rest.labels],
        types: [type, ...rest.types],
      })),
    );
  };
  const labellings = [...given[0]].flatMap((l) => from(0, l));
  if (labellings.length === 0) return { refused: { key: "graphFrame.cypherDropNoPair" } };

  // A node written with no variable is given one, so its branch can return it.
  const used = new Set([...query.matchAll(/\b[A-Za-z_]\w*\b/g)].map((m) => m[0]));
  const within = (i: number) =>
    i > 0 && i < chain.rels.length && !chain.rels[i - 1].variable && !chain.rels[i].variable;
  const variables = chain.nodes.map((n, i) => {
    if (n.variable || !unlabelled || within(i)) return n.variable;
    let name = `n${i + 1}`;
    for (let k = 2; used.has(name); k++) name = `n${i + 1}_${k}`;
    used.add(name);
    return name;
  });
  const endpoints = variables.filter(
    (v, i) => v !== "" && (chain.nodes[i].label === null || !chain.nodes[i].variable),
  );
  const branches = labellings.map(({ labels, types }) => {
    const node = (i: number) => {
      const props = chain.nodes[i].properties ? ` ${chain.nodes[i].properties}` : "";
      return `(${variables[i]}:${labels[i]}${props})`;
    };
    const pattern = chain.rels
      .map((rel, i) => {
        const props = rel.properties ? ` ${rel.properties}` : "";
        const body = `[${rel.variable}:${types[i]}${props}]`;
        const hop =
          rel.direction === "out"
            ? `-${body}->`
            : rel.direction === "in"
              ? `<-${body}-`
              : `-${body}-`;
        return `${hop}${node(i + 1)}`;
      })
      .join("");
    return `MATCH ${node(0)}${pattern}\n${withEndpoints(chain.rest, endpoints)}`;
  });
  return { branches, notices: unlabelled ? [{ key: "graphFrame.cypherDropLabelled" }] : [] };
}

/** ``rest`` (WHERE, RETURN, paging) with each of ``endpoints`` its RETURN does not already name. */
function withEndpoints(rest: string, endpoints: readonly string[]): string {
  const last = lastReturn(rest);
  if (last === null) return rest;
  const { before, own, paging } = last;
  const named = itemsOf(own);
  const added = named.includes("*") ? [] : endpoints.filter((v) => !named.includes(v));
  const projection = [own, ...added].join(", ");
  return `${before ? `${before}\n` : ""}RETURN ${projection}${paging && ` ${paging}`}`;
}

/**
 * The query Show children (``way`` "children") or Show parents ("parents") of the nodes ``ids`` of
 * ``label`` runs: their relationships out of (into) them, the other end labelled from the schema within
 * ``scope``, one MATCH per label pair, unioned. Null where no relationship within ``scope`` has one.
 */
export function neighboursQuery(
  label: string,
  ids: readonly number[],
  way: "children" | "parents",
  schemaRels: readonly SchemaRel[],
  parameterized: ReadonlySet<string>,
  scope: PathScope,
): string | null {
  const pattern = way === "children" ? `(n:${label})-[r]->(child)` : `(parent)-[r]->(n:${label})`;
  const other = way === "children" ? "child" : "parent";
  const done = labelEndpoints(
    `MATCH ${pattern} WHERE id(n) IN [${ids.join(", ")}] RETURN n, r, ${other}`,
    schemaRels,
    parameterized,
    scope,
  );
  return done === null || "refused" in done ? null : done.branches.join("\nUNION ALL\n");
}
