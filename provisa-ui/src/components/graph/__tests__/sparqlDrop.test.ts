// Copyright (c) 2026 Kenneth Stott
// Canary: 19c4ae60-3fb7-4c12-96d8-e0a7f5d2b143
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2135: what a pill dropped on a SPARQL frame does to its query.

import { describe, expect, it } from "vitest";
import { droppedQuery, vocabularyScope, type SparqlDrop, type SparqlDropped } from "../sparqlDrop";
import type { SparqlVocabulary } from "../sparql";
import type { PathScope } from "../dropPath";
import type { CyElement, CyInstance } from "../cytoscape-types";
import { nodeAtPoint, nodeUnder } from "../canvas/canvas-helpers";

const B = "https://x.example/vocab";
const cls = (domain: string, name: string): SparqlVocabulary["classes"][number] => ({
  iri: `${B}/${domain}/${name}`,
  kind: "table",
  labels: [name],
  parameterized: false,
  parameterized_labels: [],
  superclasses: [],
});
const edge = (type: string, source: string, target: string) => ({
  iri: `${B}/rel/${type}`,
  type,
  source,
  target,
  join: `${type} ${source} ${target}`,
});
const vocabulary: SparqlVocabulary = {
  base: "https://x.example",
  prefixes: {
    rdf: "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
    rel: `${B}/rel/`,
    ps: `${B}/ps/`,
    hr: `${B}/hr/`,
  },
  classes: [
    cls("ps", "pets"),
    cls("ps", "inquiries"),
    cls("ps", "users"),
    cls("ps", "vets"),
    cls("ps", "lonely"),
    cls("hr", "staff"),
    cls("hr", "far1"),
    cls("hr", "far2"),
    cls("hr", "far3"),
    cls("hr", "far4"),
    cls("hr", "far5"),
  ],
  predicates: [
    { iri: `${B}/ps/users#email`, kind: "column", label: "users", property: "email" },
    { iri: `${B}/ps/pets#name`, kind: "column", label: "pets", property: "name" },
  ],
  edges: [
    edge("HAS_INQUIRY", "pets", "inquiries"),
    edge("SUBMITTED", "users", "inquiries"),
    edge("SUBMITTED_BY", "inquiries", "users"),
    edge("TREATED_BY", "pets", "vets"),
    edge("EMPLOYS", "vets", "staff"),
    edge("F1", "staff", "far1"),
    edge("F2", "far1", "far2"),
    edge("F3", "far2", "far3"),
    edge("F4", "far3", "far4"),
    edge("F5", "far4", "far5"),
  ],
  concepts: [],
};

const FRAME = `PREFIX ps: <${B}/ps/>
PREFIX rel: <${B}/rel/>
SELECT * WHERE {
  ?s a ps:pets .
  ?s rel:HAS_INQUIRY ?o .
  ?o a ps:inquiries .
}
LIMIT 25`;

/** Every class of ``v`` as a label of the domain its IRI names; ``checked`` the selected domains
 * (none: every domain), ``system`` the system domains. */
const scopeOf = (
  v: SparqlVocabulary,
  checked: string[] = [],
  system: string[] = [],
): PathScope => ({
  nodeLabels: v.classes.map((c) => {
    const domainId = c.iri.slice(B.length + 1).split("/")[0];
    return {
      domainLabel: null,
      domainId,
      tableLabel: c.labels[0],
      systemDomain: system.includes(domainId),
    };
  }),
  checkedDomains: new Set(checked),
});
const SCOPE = scopeOf(vocabulary);
const iri = (name: string) => `${B}/ps/${name}`;
const drop = (query: string, what: SparqlDrop, on: { iri: string; label: string } | null = null) =>
  droppedQuery(query, what, vocabulary, on, [], SCOPE);
const queryOf = (d: SparqlDropped): string => {
  if ("refused" in d) throw new Error(d.refused.key);
  return d.query;
};
const refusal = (d: SparqlDropped) => ("refused" in d ? d.refused : null);

describe("a class dropped on a frame", () => {
  it("joins the class by a relationship, not by its type alone", () => {
    const q = queryOf(drop(FRAME, { kind: "class", iri: iri("users") }));
    expect(q).toContain("OPTIONAL { ?users rel:SUBMITTED ?o . ?users a ps:users . }");
    expect(q).toContain("OPTIONAL { ?o rel:SUBMITTED_BY ?users2 . ?users2 a ps:users . }");
    expect(q).not.toMatch(/^\s*\?users a ps:users \.\s*$/m);
  });

  it("adds a pattern per step, its intermediate classes typed, all in one OPTIONAL", () => {
    const q = queryOf(drop(FRAME, { kind: "class", iri: `${B}/hr/staff` }));
    expect(q).toContain(
      "OPTIONAL { ?s rel:TREATED_BY ?vets . ?vets a ps:vets . ?vets rel:EMPLOYS ?staff . ?staff a hr:staff . }",
    );
    expect(q).toContain(`PREFIX hr: <${B}/hr/>`);
  });

  it("says by name that a class joins nothing, and adds nothing", () => {
    const d = drop(FRAME, { kind: "class", iri: iri("lonely") });
    expect(refusal(d)).toEqual({
      key: "graphFrame.sparqlDropNoPath",
      values: { name: "ps:lonely", classes: "ps:pets, ps:inquiries" },
    });
  });

  it("says when the path is past the cap", () => {
    const d = drop(FRAME, { kind: "class", iri: `${B}/hr/far5` });
    expect(refusal(d)?.key).toBe("graphFrame.sparqlDropTooFar");
    expect(refusal(d)?.values).toMatchObject({ hops: 7, most: 4 });
  });

  it("keeps every relationship of a one-hop path whole, each from the one variable", () => {
    const v = {
      ...vocabulary,
      edges: [1, 2, 3, 4, 5, 6, 7].map((n) => edge(`R${n}`, "pets", "users")),
    };
    const q = `SELECT * WHERE { ?s a <${iri("pets")}> }`;
    const d = droppedQuery(q, { kind: "class", iri: iri("users") }, v, null, [], scopeOf(v));
    if ("refused" in d) throw new Error(d.refused.key);
    expect(d.query.match(/OPTIONAL \{ \?s rel:R\d /g)).toHaveLength(7);
    expect(d.notices).toEqual([]);
  });

  it("keeps every variable unique over drops", () => {
    const once = queryOf(drop(FRAME, { kind: "class", iri: iri("users") }));
    const twice = queryOf(drop(once, { kind: "class", iri: iri("users") }));
    const introduced = [...twice.matchAll(/(\?\w+) a ps:users/g)].map((m) => m[1]);
    expect(new Set(introduced).size).toBe(introduced.length);
    expect(introduced.length).toBeGreaterThan(2);
  });

  it("names the new variables in a named SELECT", () => {
    const q = queryOf(
      drop(FRAME.replace("SELECT *", "SELECT DISTINCT ?s ?o"), {
        kind: "class",
        iri: `${B}/ps/vets`,
      }),
    );
    expect(q).toContain("SELECT DISTINCT ?s ?o ?vets WHERE {");
  });

  it("adds the path to a CONSTRUCT's template and its WHERE", () => {
    const q = queryOf(
      drop(`CONSTRUCT { ?s ?p ?x } WHERE { ?s a <${iri("pets")}> ; ?p ?x } LIMIT 25`, {
        kind: "class",
        iri: iri("vets"),
      }),
    );
    expect(q).toMatch(
      /CONSTRUCT \{ \?s \?p \?x \.\n {2}\?s rel:TREATED_BY \?vets \. \?vets a ps:vets \.\n\}/,
    );
    expect(q).toMatch(
      /OPTIONAL \{ \?s rel:TREATED_BY \?vets \. \?vets a ps:vets \. \}\n\} LIMIT 250/,
    );
  });

  it("writes out the short CONSTRUCT, whose pattern can hold no OPTIONAL", () => {
    const q = queryOf(
      drop(`CONSTRUCT WHERE { ?s a <${iri("pets")}> }`, { kind: "class", iri: iri("vets") }),
    );
    expect(q).toMatch(/CONSTRUCT \{\n {2}\?s a <[^>]+> \.\n {2}\?s rel:TREATED_BY/);
    expect(q).toMatch(/\} WHERE \{\n {2}\?s a <[^>]+>[\s\S]*OPTIONAL/);
  });

  it("reads classes from the frame's other triples too", () => {
    const q = queryOf(
      drop(`SELECT * WHERE { ?a <${B}/rel/TREATED_BY> ?b }`, {
        kind: "class",
        iri: `${B}/hr/staff`,
      }),
    );
    expect(q).toContain("OPTIONAL { ?b rel:EMPLOYS ?staff");
  });

  it("raises a LIMIT so rows are not cut, and keeps a query without one", () => {
    const d = drop(FRAME, { kind: "class", iri: iri("vets") });
    if ("refused" in d) throw new Error(d.refused.key);
    expect(d.query).toMatch(/LIMIT 250$/);
    expect(d.limit).toBe(250);
    const open = drop(FRAME.replace("LIMIT 25", ""), { kind: "class", iri: iri("vets") });
    if ("refused" in open) throw new Error(open.refused.key);
    expect(open.query).not.toContain("LIMIT");
    expect(open.limit).toBeUndefined();
  });

  it("starts from the node it was dropped on, and only there", () => {
    const node = { iri: "https://x.example/id/ps/pets/3", label: "ps:pets" };
    const q = queryOf(drop(FRAME, { kind: "class", iri: iri("vets") }, node));
    expect(q).toContain(
      `OPTIONAL { ?s rel:TREATED_BY ?vets . ?vets a ps:vets . FILTER(?s = <${node.iri}>) }`,
    );
  });

  it("refuses a node no variable holds", () => {
    const node = { iri: "https://x.example/id/ps/users/3", label: "ps:users" };
    expect(refusal(drop(FRAME, { kind: "class", iri: iri("vets") }, node))?.key).toBe(
      "graphFrame.sparqlDropNode",
    );
  });

  it("says when the result names no class to join to", () => {
    expect(
      refusal(
        drop("SELECT * WHERE { <urn:x> ?p ?o } LIMIT 25", { kind: "class", iri: iri("vets") }),
      )?.key,
    ).toBe("graphFrame.sparqlDropNoClass");
  });
});

describe("the shapes a drop refuses", () => {
  it.each([
    ["ASK { ?s ?p ?o }", "graphFrame.sparqlDropForm"],
    ["DESCRIBE <https://x.example/id/1>", "graphFrame.sparqlDropForm"],
    ["SELECT * WHERE { { ?s a <a> } UNION { ?s a <b> } }", "graphFrame.sparqlDropUnion"],
    ["SELECT ?s WHERE { ?s a <a> } GROUP BY ?s", "graphFrame.sparqlDropGroupBy"],
    ["SELECT (COUNT(?s) AS ?n) WHERE { ?s a <a> }", "graphFrame.sparqlDropAggregate"],
    ["SELECT * WHERE { { SELECT ?s WHERE { ?s a <a> } } }", "graphFrame.sparqlDropSubquery"],
  ])("%s", (query, key) => {
    expect(refusal(drop(query, { kind: "class", iri: iri("vets") }))?.key).toBe(key);
  });

  it("does not read a word in a string for a clause", () => {
    expect(
      refusal(
        drop(`SELECT * WHERE { ?s a ps:pets FILTER(?s != "GROUP BY UNION") }`, {
          kind: "class",
          iri: iri("vets"),
        }),
      ),
    ).toBeNull();
  });
});

describe("a relationship dropped on a frame", () => {
  it("attaches to the variable holding its source", () => {
    const q = queryOf(drop(FRAME, { kind: "edge", iri: `${B}/rel/TREATED_BY` }));
    expect(q).toContain("OPTIONAL { ?s rel:TREATED_BY ?vets . ?vets a ps:vets . }");
  });

  it("attaches to the variable holding its target, against the edge", () => {
    const q = queryOf(drop(FRAME, { kind: "edge", iri: `${B}/rel/SUBMITTED` }));
    expect(q).toContain("OPTIONAL { ?users rel:SUBMITTED ?o . ?users a ps:users . }");
  });

  it("says by name when neither end is in the result", () => {
    expect(refusal(drop(FRAME, { kind: "edge", iri: `${B}/rel/F3` }))).toEqual({
      key: "graphFrame.sparqlDropNoEnd",
      values: { name: "rel:F3" },
    });
  });
});

describe("a property dropped on a frame", () => {
  it("binds a fresh variable on the class that has it", () => {
    const q = queryOf(drop(FRAME, { kind: "predicate", iri: `${B}/ps/pets#name` }));
    expect(q).toContain("OPTIONAL { ?s pets:name ?name . }");
    expect(q).toContain(`PREFIX pets: <${B}/ps/pets#>`);
  });

  it("says by name when no class of the result has it", () => {
    expect(refusal(drop(FRAME, { kind: "predicate", iri: `${B}/ps/users#email` }))?.key).toBe(
      "graphFrame.sparqlDropNoProperty",
    );
  });
});

describe("a domain dropped on a frame", () => {
  it("reaches the nearest of its classes the result does not hold", () => {
    const q = queryOf(drop(FRAME, { kind: "domain", prefix: "hr" }));
    expect(q).toContain("?staff a hr:staff");
    expect(q).not.toContain("far1");
  });

  it("names the domain when nothing joins it", () => {
    const v = { ...vocabulary, edges: [] };
    const d = droppedQuery(FRAME, { kind: "domain", prefix: "hr" }, v, null, [], scopeOf(v));
    expect(refusal(d)).toMatchObject({
      key: "graphFrame.sparqlDropNoPath",
      values: { name: "hr" },
    });
  });
});

describe("the node at a point of a drawing", () => {
  const node = (id: string, x1: number, y1: number): CyElement =>
    ({
      id: () => id,
      data: () => ({ id: 1, label: id, tableLabel: id, properties: {} }),
      renderedPosition: () => ({ x: x1 + 10, y: y1 + 10 }),
      renderedBoundingBox: () => ({ x1, y1, x2: x1 + 20, y2: y1 + 20, w: 20, h: 20 }),
    }) as unknown as CyElement;
  const a = node("a", 0, 0);
  const b = node("b", 5, 5);
  const far = node("far", 100, 100);
  const cy = {
    nodes: () => [a, b, far],
    container: () => ({ getBoundingClientRect: () => ({ left: 200, top: 100 }) }),
  } as unknown as CyInstance;

  it("reads a page's point against the canvas", () => {
    expect(nodeAtPoint(cy, 310, 210)?.label).toBe("far");
    expect(nodeAtPoint(cy, 260, 160)).toBeNull();
  });

  it("finds what a dragged node was let go on, never itself", () => {
    expect(nodeUnder(cy, a)?.label).toBe("b");
    expect(nodeUnder(cy, far)).toBeNull();
  });
});

describe("REQ-2135 a parameterized table on a SPARQL frame", () => {
  const taken = (name: string) => ({
    ...cls("ps", name),
    parameterized: true,
    parameterized_labels: [name],
  });
  const withTaken: SparqlVocabulary = {
    ...vocabulary,
    classes: [...vocabulary.classes, taken("by_status")],
    edges: [
      edge("VIA", "pets", "by_status"),
      edge("BACK", "by_status", "staff"),
      ...vocabulary.edges,
    ],
  };
  const on = (what: SparqlDrop) =>
    droppedQuery(FRAME, what, withTaken, null, [], scopeOf(withTaken));

  it("is no way through: the path goes round it", () => {
    const q = queryOf(on({ kind: "class", iri: `${B}/hr/staff` }));
    expect(q).not.toContain("by_status");
    expect(q).toContain("rel:TREATED_BY");
    expect(q).toContain("rel:EMPLOYS");
  });

  it("is refused by name when dropped", () => {
    expect(refusal(on({ kind: "class", iri: iri("by_status") }))).toEqual({
      key: "graphFrame.sparqlDropParameterized",
      values: { name: "ps:by_status" },
    });
  });

  it("is refused by name as a domain of nothing else", () => {
    const v: SparqlVocabulary = {
      ...withTaken,
      prefixes: { ...withTaken.prefixes, only: `${B}/only/` },
      classes: [...withTaken.classes, { ...taken("x"), iri: `${B}/only/x` }],
    };
    const d = droppedQuery(FRAME, { kind: "domain", prefix: "only" }, v, null, [], scopeOf(v));
    expect(refusal(d)).toMatchObject({ key: "graphFrame.sparqlDropParameterized" });
  });

  it("is left out of a domain's classes", () => {
    const q = queryOf(on({ kind: "domain", prefix: "ps" }));
    expect(q).not.toContain("by_status");
  });

  it("is never what a relationship pill adds", () => {
    expect(refusal(on({ kind: "edge", iri: `${B}/rel/VIA` }))).toEqual({
      key: "graphFrame.sparqlDropEdgeParameterized",
      values: { name: "rel:VIA" },
    });
  });
});

describe("REQ-2135 a join declared from both ends on a SPARQL frame", () => {
  it("adds one path, with no left-out notice", () => {
    const v: SparqlVocabulary = {
      ...vocabulary,
      edges: vocabulary.edges.map((e) =>
        e.type === "SUBMITTED" || e.type === "SUBMITTED_BY" ? { ...e, join: "one join" } : e,
      ),
    };
    const d = droppedQuery(FRAME, { kind: "class", iri: iri("users") }, v, null, [], scopeOf(v));
    const q = queryOf(d);
    expect(q.match(/OPTIONAL/g)).toHaveLength(1);
    expect("notices" in d && d.notices).toEqual([]);
  });
});

describe("REQ-2135 a pill dropped on ?s ?p ?o", () => {
  const OPEN = "SELECT * WHERE {\n  ?s ?p ?o\n}\nLIMIT 25";

  it.each<[string, SparqlDrop]>([
    ["class", { kind: "class", iri: iri("users") }],
    ["relationship", { kind: "edge", iri: `${B}/rel/TREATED_BY` }],
    ["property", { kind: "predicate", iri: `${B}/ps/users#email` }],
  ])("stays refused for a %s: it names no class to start from", (_, what) => {
    expect(refusal(drop(OPEN, what))).toEqual({ key: "graphFrame.sparqlDropNoClass" });
  });

  it("joins once a variable has a class", () => {
    const typed = `PREFIX ps: <${B}/ps/>\nSELECT * WHERE { ?s ?p ?o . ?s a ps:pets } LIMIT 25`;
    expect(queryOf(drop(typed, { kind: "class", iri: iri("inquiries") }))).toContain(
      "rel:HAS_INQUIRY",
    );
  });
});

describe("REQ-2135 a SPARQL drop's one path, within the selected domains", () => {
  // The maintainer's case (2026-11-17): Domains PetStore and Shelter, users and inquiries drawn,
  // employees dropped. The registered-tables class of the meta domain joins every table to every
  // other (HAS_TABLE), and the drop went through it: two OPTIONALs, from ?s and from ?inquiries,
  // their employees related by no condition, which the server refused as a cross join.
  const META = (name: string) => ({ ...cls("meta", name) });
  const SHOT: SparqlVocabulary = {
    ...vocabulary,
    prefixes: { ...vocabulary.prefixes, shelter: `${B}/shelter/`, meta: `${B}/meta/` },
    classes: [
      cls("ps", "users"),
      cls("ps", "inquiries"),
      cls("ps", "pets"),
      cls("shelter", "employees"),
      cls("shelter", "assignments"),
      META("registered_tables"),
    ],
    edges: [
      edge("SUBMITTED", "users", "inquiries"),
      edge("SUBMITTED_BY", "inquiries", "users"),
      edge("HAS_TABLE", "users", "registered_tables"),
      edge("HAS_TABLE", "inquiries", "registered_tables"),
      edge("HAS_TABLE", "employees", "registered_tables"),
    ],
  };
  const SHOT_FRAME = `PREFIX ps: <${B}/ps/>
PREFIX rel: <${B}/rel/>
SELECT * WHERE {
  ?s a ps:users .
  OPTIONAL { ?inquiries rel:SUBMITTED_BY ?s . ?inquiries a ps:inquiries . }
}
LIMIT 25`;
  const selected = (v: SparqlVocabulary) => scopeOf(v, ["ps", "shelter"], ["meta"]);
  const employees = { kind: "class" as const, iri: `${B}/shelter/employees` };

  it("never passes through the meta domain's registered tables: no path is refused by name", () => {
    const d = droppedQuery(SHOT_FRAME, employees, SHOT, null, [], selected(SHOT));
    expect(refusal(d)).toEqual({
      key: "graphFrame.sparqlDropNoPath",
      values: { name: "shelter:employees", classes: "ps:users, ps:inquiries" },
    });
  });

  it("takes the selected domains' longer path over the meta domain's shorter one, in one OPTIONAL", () => {
    const v: SparqlVocabulary = {
      ...SHOT,
      edges: [
        ...SHOT.edges,
        edge("ABOUT", "inquiries", "pets"),
        edge("ASSIGNED_PET", "assignments", "pets"),
        edge("IS_EMPLOYEE", "assignments", "employees"),
      ],
    };
    const q = queryOf(droppedQuery(SHOT_FRAME, employees, v, null, [], selected(v)));
    expect(q).not.toContain("registered_tables");
    expect(q).not.toContain("HAS_TABLE");
    expect(q.match(/OPTIONAL/g)).toHaveLength(2);
    expect(q).toContain(
      "OPTIONAL { ?inquiries rel:ABOUT ?pets . ?pets a ps:pets . " +
        "?assignments rel:ASSIGNED_PET ?pets . ?assignments a shelter:assignments . " +
        "?assignments rel:IS_EMPLOYEE ?employees . ?employees a shelter:employees . }",
    );
  });

  it("never passes through a class of an unselected domain", () => {
    const v: SparqlVocabulary = {
      ...SHOT,
      edges: [
        ...SHOT.edges,
        edge("ABOUT", "inquiries", "pets"),
        edge("CARED", "pets", "employees"),
      ],
    };
    const d = droppedQuery(SHOT_FRAME, employees, v, null, [], scopeOf(v, ["shelter"], ["meta"]));
    expect(refusal(d)?.key).toBe("graphFrame.sparqlDropNoPath");
  });

  it("adds the links of every class one hop away, each its own OPTIONAL", () => {
    // Amended 2026-12-26, as in the Cypher view: vets are one hop from ?s (pets) and ?o (inquiries).
    const both: SparqlVocabulary = {
      ...vocabulary,
      edges: [...vocabulary.edges, edge("ANSWERED_BY", "inquiries", "vets")],
    };
    const q = queryOf(
      droppedQuery(FRAME, { kind: "class", iri: iri("vets") }, both, null, [], scopeOf(both)),
    );
    expect(q).toContain("OPTIONAL { ?s rel:TREATED_BY ?vets . ?vets a ps:vets . }");
    expect(q).toContain("OPTIONAL { ?o rel:ANSWERED_BY ?vets2 . ?vets2 a ps:vets . }");
  });

  it("joins along one path when several are as short, from one variable", () => {
    // ?s (pets) and ?o (inquiries) are each two hops from staff, through vets.
    const tied: SparqlVocabulary = {
      ...vocabulary,
      edges: [...vocabulary.edges, edge("ANSWERED_BY", "inquiries", "vets")],
    };
    const q = queryOf(
      droppedQuery(FRAME, { kind: "class", iri: `${B}/hr/staff` }, tied, null, [], scopeOf(tied)),
    );
    expect(q.match(/OPTIONAL/g)).toHaveLength(1);
    expect(q).toContain(
      "OPTIONAL { ?s rel:TREATED_BY ?vets . ?vets a ps:vets . ?vets rel:EMPLOYS ?staff . ?staff a hr:staff . }",
    );
  });
});

describe("REQ-2135 the selected domains in a vocabulary's own labels", () => {
  // /data/graph-schema names a label Domain:Table; the vocabulary names it by its label-map key.
  const graphSchema = (checked: string[]): PathScope => ({
    nodeLabels: [
      { domainLabel: "PetStore", domainId: "ps", tableLabel: "Users", systemDomain: false },
      { domainLabel: "Shelter", domainId: "shelter", tableLabel: "Employees", systemDomain: false },
      { domainLabel: "Meta", domainId: "meta", tableLabel: "RegisteredTables", systemDomain: true },
    ],
    checkedDomains: new Set(checked),
  });
  const v: SparqlVocabulary = {
    ...vocabulary,
    prefixes: { ...vocabulary.prefixes, shelter: `${B}/shelter/`, meta: `${B}/meta/` },
    classes: [
      cls("ps", "users"),
      cls("ps", "inquiries"),
      cls("shelter", "employees"),
      cls("meta", "registered_tables"),
      { ...cls("ps", "users"), iri: `${B}/term/Customer`, kind: "term" },
    ],
    edges: [
      edge("SUBMITTED_BY", "inquiries", "users"),
      edge("HAS_TABLE", "users", "registered_tables"),
      edge("HAS_TABLE", "employees", "registered_tables"),
    ],
  };

  it("places each table class's labels in the domain its IRI names, system as the graph schema says", () => {
    expect(vocabularyScope(v, graphSchema(["ps", "shelter"]))).toEqual({
      nodeLabels: [
        { domainLabel: null, domainId: "ps", tableLabel: "users", systemDomain: false },
        { domainLabel: null, domainId: "ps", tableLabel: "inquiries", systemDomain: false },
        { domainLabel: null, domainId: "shelter", tableLabel: "employees", systemDomain: false },
        {
          domainLabel: null,
          domainId: "meta",
          tableLabel: "registered_tables",
          systemDomain: true,
        },
      ],
      checkedDomains: new Set(["ps", "shelter"]),
    });
  });

  it("keeps a drop from the meta domain's registered tables", () => {
    const q = `PREFIX ps: <${B}/ps/>\nSELECT * WHERE { ?s a ps:users } LIMIT 25`;
    const d = droppedQuery(
      q,
      { kind: "class", iri: `${B}/shelter/employees` },
      v,
      null,
      [],
      vocabularyScope(v, graphSchema(["ps", "shelter"])),
    );
    expect(refusal(d)).toEqual({
      key: "graphFrame.sparqlDropNoPath",
      values: { name: "shelter:employees", classes: "ps:users" },
    });
  });

  it("says which class is of a domain the graph schema does not list", () => {
    const stray: SparqlVocabulary = {
      ...v,
      prefixes: { ...v.prefixes, hr: `${B}/hr/` },
      classes: [...v.classes, cls("hr", "staff")],
    };
    expect(() => vocabularyScope(stray, graphSchema([]))).toThrow(
      `the class ${B}/hr/staff is of no domain the graph schema lists`,
    );
  });
});
