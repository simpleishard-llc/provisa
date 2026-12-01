// Copyright (c) 2026 Kenneth Stott
// Canary: 3b9f6d28-4e1a-4c57-8d03-a2f5e7b1c964
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2135 phase 5: SPARQL in the graph visualizer -- IRIs compacted by the vocabulary's prefixes, a
// pill's pattern added to the query in the bar, and an answer made a frame.

import type { FrameData } from "../graph-model";
import { describe, it, expect } from "vitest";
import {
  addPattern,
  compactIri,
  freshVariable,
  parseNTriples,
  sparqlStatement,
  triplesGraph,
  pickedQuery,
  relationshipPattern,
  type RdfCell,
  type SparqlVocabulary,
  iriTail,
  sparqlDrawn,
  withPrefixes,
  LITERAL_LABEL,
} from "../sparql";

const BASE = "https://provisa.example";
const P = {
  rdf: "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
  xsd: "http://www.w3.org/2001/XMLSchema#",
  term: `${BASE}/vocab/term/`,
  rel: `${BASE}/vocab/rel/`,
  sales: `${BASE}/vocab/sales/`,
  "sales-id": `${BASE}/id/sales/`,
};

describe("an IRI", () => {
  it("is compacted by the longest prefix whose namespace starts it", () => {
    expect(compactIri(`${BASE}/vocab/sales/orders`, P)).toBe("sales:orders");
    expect(compactIri(`${P.rdf}type`, P)).toBe("rdf:type");
  });

  it("stays whole, in angle brackets, where no prefix makes a plain local name", () => {
    expect(compactIri("https://elsewhere.example/x", P)).toBe("<https://elsewhere.example/x>");
    // A local name a prefixed name cannot hold.
    expect(compactIri(`${BASE}/vocab/sales/orders#amount`, P)).toBe(
      `<${BASE}/vocab/sales/orders#amount>`,
    );
  });
});

describe("a pill's pattern", () => {
  it("is added to the query's last group, with the PREFIX lines its terms need", () => {
    const q = "SELECT * WHERE {\n  ?s ?p ?o\n}\nLIMIT 25";
    expect(addPattern(q, "?s a sales:orders .", ["sales:orders"], P)).toBe(
      `PREFIX sales: <${P.sales}>\nSELECT * WHERE {\n  ?s ?p ?o .\n  ?s a sales:orders .\n}\nLIMIT 25`,
    );
  });

  it("declares a prefix once", () => {
    const q = `PREFIX sales: <${P.sales}>\nSELECT * WHERE { ?s a sales:orders . }`;
    expect(addPattern(q, "?s sales:amount ?o .", ["sales:amount"], P)).toBe(
      `PREFIX sales: <${P.sales}>\nSELECT * WHERE { ?s a sales:orders .\n  ?s sales:amount ?o .\n}`,
    );
  });

  it("ends the group's last triple first, where it is left open", () => {
    expect(
      addPattern("SELECT * WHERE { ?s ?p ?o }", "?s a sales:orders .", ["sales:orders"], P),
    ).toBe(`PREFIX sales: <${P.sales}>\nSELECT * WHERE { ?s ?p ?o .\n  ?s a sales:orders .\n}`);
  });

  it("starts a SELECT where the bar holds no group", () => {
    expect(addPattern("", "?s a sales:orders .", ["sales:orders"], P)).toBe(
      `PREFIX sales: <${P.sales}>\nSELECT * WHERE {\n  ?s a sales:orders .\n}\nLIMIT 25`,
    );
  });

  it("takes a variable the query does not name yet", () => {
    expect(freshVariable("SELECT ?o WHERE { ?s ?p ?o }", "o")).toBe("?o2");
    expect(freshVariable("SELECT ?o ?o2 WHERE { ?s ?p ?o . ?s ?q ?o2 }", "o")).toBe("?o3");
    expect(freshVariable("SELECT * WHERE { ?s ?p ?x }", "o")).toBe("?o");
  });

  it("is a declaration alone for a prefix", () => {
    expect(withPrefixes("ASK { ?s ?p ?o }", ["term"], P)).toBe(
      `PREFIX term: <${P.term}>\nASK { ?s ?p ?o }`,
    );
  });
});

const NT = [
  `<${BASE}/id/sales/orders/1> <${P.rdf}type> <${BASE}/vocab/sales/orders> .`,
  `<${BASE}/id/sales/orders/1> <${BASE}/vocab/sales/amount> "12.50"^^<${P.xsd}decimal> .`,
  `<${BASE}/id/sales/orders/2> <${BASE}/vocab/sales/amount> "12.50"^^<${P.xsd}decimal> .`,
  `<${BASE}/id/sales/orders/1> <${BASE}/vocab/sales/note> "said \\"hi\\""@en .`,
].join("\n");

describe("a CONSTRUCT's triples", () => {
  it("are read from N-Triples, each term as the answer gave it", () => {
    const triples = parseNTriples(NT, P);
    expect(triples).toHaveLength(4);
    expect(triples[1].o).toMatchObject({
      rdfTerm: "literal",
      value: "12.50",
      datatype: `${P.xsd}decimal`,
    });
    expect(triples[3].o).toMatchObject({ rdfTerm: "literal", value: 'said "hi"', lang: "en" });
    expect(triples[0].p.shown).toBe("rdf:type");
  });

  it("are drawn with each literal object a property of its subject", () => {
    const { nodes, edges } = triplesGraph(parseNTriples(NT, P));
    expect([...nodes.values()].some((n) => n.label === LITERAL_LABEL)).toBe(false);
    // Only the rdf:type triple joins two resources.
    expect([...edges.values()].map((e) => e.type)).toEqual(["rdf:type"]);
    const byIri = (iri: string) =>
      [...nodes.values()].find((n) => n.properties.iri === `${BASE}/id/sales/orders/${iri}`);
    expect(byIri("1")?.properties).toMatchObject({
      "sales:amount": "12.50",
      "sales:note": '"said "hi""@en',
    });
    expect(byIri("2")?.properties).toMatchObject({ "sales:amount": "12.50" });
  });

  it("hold a predicate's several literals as a list", () => {
    const nt = [
      `<${BASE}/id/a> <${BASE}/vocab/sales/tag> "x" .`,
      `<${BASE}/id/a> <${BASE}/vocab/sales/tag> "y" .`,
    ].join("\n");
    const { nodes } = triplesGraph(parseNTriples(nt, P));
    expect([...nodes.values()][0].properties["sales:tag"]).toEqual(["x", "y"]);
  });

  it("are drawn, on the toggle: resources by their class, each literal a node of its own", () => {
    const { nodes, edges } = triplesGraph(parseNTriples(NT, P), true);
    const resources = [...nodes.values()].filter((n) => n.label !== LITERAL_LABEL);
    const literals = [...nodes.values()].filter((n) => n.label === LITERAL_LABEL);
    // Order 1 is typed; order 2 has no type triple, so it is drawn by its namespace's prefix.
    // Captioned by its first string literal, else by the tail of its IRI; a class by its name.
    expect(resources.map((n) => [n.properties.name, n.label]).sort()).toEqual([
      ["orders", "sales"],
      ["orders/2", "Resource"],
      ['said "hi"', "sales:orders"],
    ]);
    // The same literal under two subjects is two nodes.
    expect(literals.map((n) => n.properties.name).sort()).toEqual([
      '"said "hi""@en',
      "12.50",
      "12.50",
    ]);
    expect([...edges.values()].map((e) => e.type).sort()).toEqual([
      "rdf:type",
      "sales:amount",
      "sales:amount",
      "sales:note",
    ]);
  });

  it("are keyed as the canvas keys a node, so each edge is drawn between its ends", () => {
    // GraphCanvas draws an edge only when both its ends are in the frame's nodes under
    // `${label}:${id}`, as a Cypher frame keys them.
    const { nodes, edges } = triplesGraph(parseNTriples(NT, P), true);
    for (const [key, n] of nodes) expect(key).toBe(`${n.label}:${n.id}`);
    for (const e of edges.values()) {
      expect(nodes.has(`${e.startNode.label}:${e.startNode.id}`)).toBe(true);
      expect(nodes.has(`${e.endNode.label}:${e.endNode.id}`)).toBe(true);
    }
  });
});

const response = (body: string, type: string, status = 200) =>
  new Response(body, { status, headers: { "Content-Type": type } });

describe("an answer of /data/sparql", () => {
  it("is a SELECT's rows, each term compacted for showing and whole for its title", async () => {
    const st = await sparqlStatement(
      "SELECT ?s ?amount WHERE { ?s sales:amount ?amount }",
      response(
        JSON.stringify({
          head: { vars: ["s", "amount"] },
          results: {
            bindings: [
              {
                s: { type: "uri", value: `${BASE}/vocab/sales/x` },
                amount: { type: "literal", value: "3", datatype: `${P.xsd}integer` },
              },
              { s: { type: "uri", value: `${BASE}/vocab/sales/y` } },
            ],
          },
        }),
        "application/sparql-results+json",
      ),
      P,
    );
    expect(st.status).toBe("done");
    expect(st.columns).toEqual(["s", "amount"]);
    expect(st.rows[0].s).toMatchObject({ rdfTerm: "iri", shown: "sales:x" });
    expect(st.rows[0].amount).toMatchObject({ rdfTerm: "literal", shown: "3" });
    // An unbound variable is empty.
    expect(st.rows[1].amount).toBeNull();
    expect(st.nodes.size).toBe(0);
    // What its export is written as: SPARQL results.
    expect(st.sparqlForm).toBe("rows");
  });

  it("is an ASK's answer", async () => {
    const st = await sparqlStatement(
      "ASK { ?s ?p ?o }",
      response(JSON.stringify({ head: {}, boolean: true }), "application/sparql-results+json"),
      P,
    );
    expect(st.rows).toEqual([{ ask: true }]);
    expect(st.sparqlForm).toBe("boolean");
  });

  it("is a CONSTRUCT's graph, its triples the table", async () => {
    const st = await sparqlStatement(
      "CONSTRUCT { ?s ?p ?o } WHERE { ?s ?p ?o }",
      response(NT, "application/n-triples"),
      P,
    );
    expect(st.nodes.size).toBe(3);
    expect(st.edges.size).toBe(1);
    expect(st.sparqlTriples).toHaveLength(4);
    expect(st.columns).toEqual(["subject", "predicate", "object"]);
    // A graph: its export is RDF.
    expect(st.sparqlForm).toBe("graph");
  });

  it("is a refusal's message", async () => {
    const st = await sparqlStatement(
      "SELECT",
      response(JSON.stringify({ error: "Unexpected end of query" }), "application/json", 400),
      P,
    );
    expect(st).toMatchObject({ status: "error", error: "Unexpected end of query" });
  });
});

const PETS: SparqlVocabulary = {
  base: BASE,
  prefixes: { "pet-store": `${BASE}/vocab/pet-store/`, rel: `${BASE}/vocab/rel/` },
  classes: [
    {
      iri: `${BASE}/vocab/pet-store/owners`,
      kind: "table",
      labels: ["pet-store:owners"],
      parameterized: false,
      parameterized_labels: [],
      superclasses: [],
    },
    {
      iri: `${BASE}/vocab/pet-store/pets`,
      kind: "table",
      labels: ["pet-store:pets"],
      parameterized: false,
      parameterized_labels: [],
      superclasses: [],
    },
  ],
  predicates: [],
  // HAS_PETS runs owner -> pets.
  edges: [
    {
      iri: `${BASE}/vocab/rel/HAS_PETS`,
      type: "HAS_PETS",
      source: "pet-store:owners",
      target: "pet-store:pets",
      join: "HAS_PETS",
    },
  ],
  concepts: [],
};
const HAS_PETS = `${BASE}/vocab/rel/HAS_PETS`;

describe("a relationship pill", () => {
  it("makes the variable that holds the source class the subject, and types the object", () => {
    const q = "SELECT * WHERE {\n  ?s a pet-store:owners .\n}";
    expect(relationshipPattern(q, HAS_PETS, PETS)).toEqual({
      pattern: "?s rel:HAS_PETS ?o . ?o a pet-store:pets .",
      terms: ["rel:HAS_PETS", "pet-store:pets"],
    });
  });

  it("makes the variable that holds the target class the object, under a fresh subject", () => {
    const q = "SELECT * WHERE {\n  ?s a pet-store:pets .\n}";
    expect(relationshipPattern(q, HAS_PETS, PETS)).toEqual({
      pattern: "?x rel:HAS_PETS ?s . ?x a pet-store:owners .",
      terms: ["rel:HAS_PETS", "pet-store:owners"],
    });
  });

  it("adds a fresh typed pair where no variable holds either class", () => {
    expect(relationshipPattern("SELECT * WHERE {\n}", HAS_PETS, PETS)).toEqual({
      pattern: "?s a pet-store:owners . ?s rel:HAS_PETS ?o . ?o a pet-store:pets .",
      terms: ["pet-store:owners", "rel:HAS_PETS", "pet-store:pets"],
    });
    // Names taken by the query are not reused.
    const q = "SELECT * WHERE {\n  ?s a pet-store:vets . ?o a pet-store:vets .\n}";
    expect(relationshipPattern(q, HAS_PETS, PETS).pattern).toBe(
      "?s2 a pet-store:owners . ?s2 rel:HAS_PETS ?o2 . ?o2 a pet-store:pets .",
    );
  });

  it("reads a class written in full as the class it is", () => {
    const q = `SELECT * WHERE {\n  ?s a <${BASE}/vocab/pet-store/owners> .\n}`;
    expect(relationshipPattern(q, HAS_PETS, PETS).pattern).toBe(
      "?s rel:HAS_PETS ?o . ?o a pet-store:pets .",
    );
  });

  it("after the pets class pill, asks for the owners that have them, ready to draw", () => {
    const first = pickedQuery("", { kind: "class", iri: `${BASE}/vocab/pet-store/pets` }, PETS);
    expect(first).toContain("?s a pet-store:pets .");
    const next = pickedQuery(first, { kind: "edge", iri: HAS_PETS }, PETS);
    expect(next).toContain("?x rel:HAS_PETS ?s . ?x a pet-store:owners .");
    expect(next).toContain("?s a pet-store:pets .");
    expect(next).not.toContain("?s rel:HAS_PETS ?o2");
    expect(next).toContain("PREFIX rel:");
  });

  it("is refused where the vocabulary has no class for an end", () => {
    const bare = { ...PETS, classes: PETS.classes.slice(0, 1) };
    expect(() => relationshipPattern("", HAS_PETS, bare)).toThrow(/no class for the label/);
    expect(() => relationshipPattern("", `${BASE}/vocab/rel/NOPE`, PETS)).toThrow(
      /no relationship/,
    );
  });
});

const iri = (path: string) => ({ type: "uri", value: `${BASE}/id/${path}` });
const answer = (vars: string[], bindings: Record<string, unknown>[]) =>
  response(
    JSON.stringify({ head: { vars }, results: { bindings } }),
    "application/sparql-results+json",
  );

describe("a SELECT of resources", () => {
  it("pairs two variables into subject and object, offered as a graph", async () => {
    const st = await sparqlStatement(
      "SELECT ?a ?b WHERE { ?a <http://x/knows> ?b }",
      answer(["a", "b"], [{ a: iri("ann"), b: iri("bob") }]),
      P,
    );
    // The predicate the query writes between them names the edge.
    expect(st.sparqlPairing).toEqual({
      subject: "a",
      predicate: null,
      object: "b",
      iri: "http://x/knows",
    });
    expect(st.nodes.size).toBe(0);
    const drawn = sparqlDrawn({ id: "f", ...st } as FrameData, false, true);
    expect(drawn.nodes.size).toBe(2);
    expect([...drawn.edges.values()].map((e) => e.type)).toEqual(["<http://x/knows>"]);
    // Not asked: still a table.
    expect(sparqlDrawn({ id: "f", ...st } as FrameData, false, false).nodes.size).toBe(0);
  });

  it("names each edge by a bound predicate", async () => {
    const q = "SELECT ?s ?p ?o WHERE { ?s ?p ?o }";
    const st = await sparqlStatement(
      q,
      answer(
        ["s", "p", "o"],
        [
          { s: iri("ann"), p: { type: "uri", value: `${P.rel}knows` }, o: iri("bob") },
          { s: iri("bob"), p: { type: "uri", value: `${P.rel}likes` }, o: iri("ann") },
        ],
      ),
      P,
    );
    expect(st.sparqlPairing).toEqual({ subject: "s", predicate: "p", object: "o" });
    const drawn = sparqlDrawn({ id: "f", ...st } as FrameData, false, true);
    expect(drawn.nodes.size).toBe(2);
    expect([...drawn.edges.values()].map((e) => e.type)).toEqual(["knows", "likes"]);
  });

  it("stays a table where a literal has no predicate, a term is unbound, or it is no pair", async () => {
    const lit = { type: "literal", value: "3" };
    const cases: [string, string[], Record<string, unknown>[]][] = [
      ["SELECT ?a ?n WHERE { ?n <http://x/n> ?a }", ["a", "n"], [{ a: iri("ann"), n: lit }]],
      ["SELECT ?a ?b WHERE { ?a <http://x/k> ?b }", ["a", "b"], [{ a: iri("ann") }]],
      [
        "SELECT ?a ?b ?c WHERE { ?a <http://x/k> ?b . ?b <http://x/k> ?c }",
        ["a", "b", "c"],
        [{ a: iri("a"), b: iri("b"), c: iri("c") }],
      ],
      ["SELECT ?a WHERE { ?a a <http://x/T> }", ["a"], [{ a: iri("ann") }]],
      ["SELECT ?a ?b WHERE { ?a <http://x/k> ?b }", ["a", "b"], []],
    ];
    for (const [q, vars, rows] of cases) {
      const st = await sparqlStatement(q, answer(vars, rows), P);
      expect(st.sparqlPairing).toBeUndefined();
    }
  });

  it("is never offered for an ASK", async () => {
    const st = await sparqlStatement(
      "ASK { ?s ?p ?o }",
      response(JSON.stringify({ head: {}, boolean: true }), "application/sparql-results+json"),
      P,
    );
    expect(st.sparqlPairing).toBeUndefined();
  });
});

describe("a CONSTRUCT frame's literal toggle", () => {
  it("draws the literals as nodes on request, and as properties otherwise", async () => {
    const st = await sparqlStatement(
      "CONSTRUCT { ?s ?p ?o } WHERE { ?s ?p ?o }",
      response(NT, "application/n-triples"),
      P,
    );
    const frame = { id: "f", ...st } as FrameData;
    expect(sparqlDrawn(frame, false, false).nodes.size).toBe(3);
    expect(sparqlDrawn(frame, true, false).nodes.size).toBe(6);
  });
});

describe("a drawn resource's caption", () => {
  const cap = (nt: string) =>
    [...triplesGraph(parseNTriples(nt, P)).nodes.values()].map((n) => n.properties.name);
  const a = `<${BASE}/id/pet-store/pets/3>`;

  it("is its name-like literal, in the order name, label, preferred label", () => {
    const lit = (p: string, v: string) => `${a} <${p}> "${v}" .`;
    expect(
      cap(
        [
          lit(`${BASE}/vocab/pet-store/pets#species`, "dog"),
          lit("http://www.w3.org/2004/02/skos/core#prefLabel", "Pref"),
          lit("http://www.w3.org/2000/01/rdf-schema#label", "Label"),
          lit(`${BASE}/vocab/pet-store/pets#name`, "Rex"),
        ].join("\n"),
      ),
    ).toEqual(["Rex"]);
    expect(
      cap(
        [
          lit(`${BASE}/vocab/pet-store/pets#species`, "dog"),
          lit("http://www.w3.org/2004/02/skos/core#prefLabel", "Pref"),
          lit("http://www.w3.org/2000/01/rdf-schema#label", "Label"),
        ].join("\n"),
      ),
    ).toEqual(["Label"]);
  });

  it("is its first string literal where none is name-like, a number being no caption", () => {
    const nt = [
      `${a} <${BASE}/vocab/pet-store/pets#age> "4"^^<${P.xsd}integer> .`,
      `${a} <${BASE}/vocab/pet-store/pets#species> "dog" .`,
    ].join("\n");
    expect(cap(nt)).toEqual(["dog"]);
  });

  it("is the tail of its IRI, not the base, where it has no string", () => {
    expect(cap(`${a} <${BASE}/vocab/pet-store/pets#age> "4"^^<${P.xsd}integer> .`)).toEqual([
      "pets/3",
    ]);
    expect(iriTail(`${BASE}/id/pet-store/pets/3`)).toBe("pets/3");
    expect(iriTail("https://x.example")).toBe("https://x.example");
  });

  it("names a class by its local name, its compacted name kept for the hover", () => {
    const nt = `${a} <${P.rdf}type> <${BASE}/vocab/sales/orders> .`;
    expect(cap(nt).sort()).toEqual(["orders", "pets/3"]);
    const cls = [...triplesGraph(parseNTriples(nt, P)).nodes.values()].find(
      (n) => n.properties.name === "orders",
    );
    expect(cls?.properties.class).toBe("sales:orders");
  });

  it("labels a drawn SELECT's nodes by the class the query types them as", async () => {
    const q = `SELECT ?s ?o WHERE { ?s a sales:orders . ?s <http://x/k> ?o . ?o a <${BASE}/vocab/sales/items> }`;
    const st = await sparqlStatement(
      q,
      answer(["s", "o"], [{ s: iri("pets/1"), o: iri("pets/2") }]),
      P,
    );
    const drawn = sparqlDrawn({ id: "f", ...st } as FrameData, false, true);
    expect([...drawn.nodes.values()].map((n) => [n.properties.name, n.label]).sort()).toEqual([
      ["pets/1", "sales:orders"],
      ["pets/2", "sales/items"],
    ]);
  });
});

describe("a SELECT a dropped path widened", () => {
  const NS = { rel: "https://x/rel/", ps: "https://x/ps/" };
  const QUERY = `SELECT * WHERE {
  ?s a ps:pets .
  ?s rel:HAS_INQUIRY ?o .
  ?o a ps:inquiries .
  OPTIONAL { ?u rel:SUBMITTED ?o . ?u a ps:users . }
}`;
  const iri = (value: string): RdfCell => ({ rdfTerm: "iri", value, shown: value });
  const rows = [
    { s: iri("https://x/pets/1"), o: iri("https://x/inq/1"), u: iri("https://x/users/1") },
    { s: iri("https://x/pets/2"), o: iri("https://x/inq/2"), u: null },
  ];
  const columns = ["s", "o", "u"];
  const answer = (body: unknown) =>
    new Response(JSON.stringify(body), {
      headers: { "content-type": "application/sparql-results+json" },
    });
  const term = (value: string) => ({ type: "uri", value });

  it("still pairs, each of its patterns joining two columns", async () => {
    const statement = await sparqlStatement(
      QUERY,
      answer({
        head: { vars: columns },
        results: {
          bindings: [
            { s: term("https://x/pets/1"), o: term("https://x/inq/1"), u: term("https://x/users/1") },
            { s: term("https://x/pets/2"), o: term("https://x/inq/2") },
          ],
        },
      }),
      NS,
    );
    expect(statement.sparqlPairing).toMatchObject({
      subject: "s",
      object: "o",
      iri: "https://x/rel/HAS_INQUIRY",
      more: [{ subject: "u", object: "o", iri: "https://x/rel/SUBMITTED" }],
    });
  });

  const drawn = () =>
    sparqlDrawn(
      {
        id: "f",
        query: QUERY,
        status: "done",
        nodes: new Map(),
        edges: new Map(),
        rows,
        columns,
        sparqlForm: "rows",
        sparqlPairing: {
          subject: "s",
          predicate: null,
          object: "o",
          iri: "https://x/rel/HAS_INQUIRY",
          more: [{ subject: "u", predicate: null, object: "o", iri: "https://x/rel/SUBMITTED" }],
        },
      },
      false,
      true,
      NS,
    );

  it("draws what the OPTIONAL reached as edges, the rows it missed staying", () => {
    const { edges, nodes } = drawn();
    expect([...edges.values()].map((e) => e.type).sort()).toEqual([
      "HAS_INQUIRY",
      "HAS_INQUIRY",
      "SUBMITTED",
    ]);
    expect(nodes.size).toBe(5);
    expect([...nodes.values()].map((n) => n.label).sort()).toEqual([
      "ps:inquiries",
      "ps:inquiries",
      "ps:pets",
      "ps:pets",
      "ps:users",
    ]);
  });

  it("keeps a node nothing joined, drawn alone", () => {
    const alone = sparqlDrawn(
      { ...drawn(), rows: [{ s: iri("https://x/pets/3"), o: null, u: null }] },
      false,
      true,
      NS,
    );
    expect([...alone.nodes.values()].map((n) => n.label)).toEqual(["ps:pets"]);
    expect(alone.edges.size).toBe(0);
  });

  it("leaves a wide SELECT of literals a table", async () => {
    const statement = await sparqlStatement(
      "SELECT ?s ?a ?b WHERE { ?s ps:a ?a OPTIONAL { ?s ps:b ?b } }",
      answer({
        head: { vars: ["s", "a", "b"] },
        results: {
          bindings: [
            {
              s: term("https://x/1"),
              a: { type: "literal", value: "1" },
              b: { type: "literal", value: "2" },
            },
          ],
        },
      }),
      NS,
    );
    expect(statement.sparqlPairing).toBeUndefined();
  });
});

describe("a SELECT that binds its relationship beside each type's triple", () => {
  // The server's export of the ontology view's untyped term hop (provisa/sparql_query/export.py):
  // a branch per term link type, each binding ?r to its predicate beside its triple, and the branch
  // where none matched. Terms 1, 2 and 3; 1 is a kind of 2, and no other link joins them.
  const NS = { rel: "https://x/vocab/rel/", ontology: "https://x/vocab/ontology/" };
  const QUERY = `PREFIX rel: <https://x/vocab/rel/>
PREFIX ontology: <https://x/vocab/ontology/>
SELECT DISTINCT ?a ?r ?b WHERE {
  {
    ?a a ontology:_terms .
    ?b a ontology:_terms .
    ?a rel:KIND_OF ?b .
    BIND(rel:KIND_OF AS ?r)
  }
  UNION
  {
    ?a a ontology:_terms .
    OPTIONAL { ?a ontology:id ?a_id }
    ?b a ontology:_terms .
    ?a rel:SYNONYM_OF ?b .
    BIND(rel:SYNONYM_OF AS ?r)
  }
  UNION
  {
    ?a a ontology:_terms .
    FILTER NOT EXISTS { ?b a ontology:_terms . ?a rel:KIND_OF ?b . }
    FILTER NOT EXISTS { ?b a ontology:_terms . ?a rel:SYNONYM_OF ?b . }
  }
}`;
  const term = (value: string) => ({ type: "uri", value });
  const answer = () =>
    new Response(
      JSON.stringify({
        head: { vars: ["a", "r", "b"] },
        results: {
          bindings: [
            {
              a: term("https://x/id/ontology/_terms/1"),
              r: term("https://x/vocab/rel/KIND_OF"),
              b: term("https://x/id/ontology/_terms/2"),
            },
            { a: term("https://x/id/ontology/_terms/2") },
            { a: term("https://x/id/ontology/_terms/3") },
          ],
        },
      }),
      { headers: { "content-type": "application/sparql-results+json" } },
    );

  it("draws each row's own link and type, not every type its query writes", async () => {
    const statement = await sparqlStatement(QUERY, answer(), NS);
    const drawn = sparqlDrawn({ id: "f", ...statement } as FrameData, false, true, NS);
    expect(
      [...drawn.edges.values()].map((e) => [
        e.startNode.properties.name,
        e.type,
        e.endNode.properties.name,
      ]),
    ).toEqual([["_terms/1", "KIND_OF", "_terms/2"]]);
    expect(drawn.nodes.size).toBe(3);
  });
});

describe("a SELECT whose UNION branches write different predicates between its two columns", () => {
  // Which branch matched a row is not in the row: with no BIND naming the predicate, the row holds
  // one link between its ends whose type it does not say, so it draws one unnamed edge.
  const NS = { rel: "https://x/vocab/rel/", ontology: "https://x/vocab/ontology/" };
  const term = (n: number) => ({ type: "uri", value: `https://x/id/ontology/_terms/${n}` });
  const rel = (name: string) => ({ type: "uri", value: `https://x/vocab/rel/${name}` });
  const answer = (vars: string[], bindings: Record<string, unknown>[]) =>
    new Response(JSON.stringify({ head: { vars }, results: { bindings } }), {
      headers: { "content-type": "application/sparql-results+json" },
    });
  const edgesOf = (drawn: FrameData) =>
    [...drawn.edges.values()].map((e) => [
      e.startNode.properties.name,
      e.type,
      e.endNode.properties.name,
    ]);
  const PREFIXES = `PREFIX rel: <https://x/vocab/rel/>
PREFIX ontology: <https://x/vocab/ontology/>
`;

  it("draws one unnamed edge per row, with no BIND", async () => {
    const query = `${PREFIXES}SELECT ?a ?b WHERE {
  { ?a rel:KIND_OF ?b . }
  UNION
  { ?a rel:SYNONYM_OF ?b . }
}`;
    const st = await sparqlStatement(
      query,
      answer(["a", "b"], [
        { a: term(1), b: term(2) },
        { a: term(3), b: term(4) },
      ]),
      NS,
    );
    const drawn = sparqlDrawn({ id: "f", ...st } as FrameData, false, true, NS);
    expect(edgesOf(drawn)).toEqual([
      ["_terms/1", "", "_terms/2"],
      ["_terms/3", "", "_terms/4"],
    ]);
  });

  it("draws one unnamed edge per row, with no BIND, where a branch holds an OPTIONAL", async () => {
    const query = `${PREFIXES}SELECT ?a ?b WHERE {
  { ?a a ontology:_terms . ?a rel:KIND_OF ?b . }
  UNION
  { ?a a ontology:_terms . OPTIONAL { ?a ontology:id ?a_id } ?a rel:SYNONYM_OF ?b . }
}`;
    const st = await sparqlStatement(
      query,
      answer(["a", "b"], [{ a: term(1), b: term(2) }, { a: term(5) }]),
      NS,
    );
    const drawn = sparqlDrawn({ id: "f", ...st } as FrameData, false, true, NS);
    expect(edgesOf(drawn)).toEqual([["_terms/1", "", "_terms/2"]]);
    expect(drawn.nodes.size).toBe(3);
  });

  it("names each row's edge by the predicate a BIND gives it", async () => {
    const query = `${PREFIXES}SELECT ?a ?r ?b WHERE {
  { ?a rel:KIND_OF ?b . BIND(rel:KIND_OF AS ?r) }
  UNION
  { ?a rel:SYNONYM_OF ?b . BIND(rel:SYNONYM_OF AS ?r) }
}`;
    const st = await sparqlStatement(
      query,
      answer(["a", "r", "b"], [
        { a: term(1), r: rel("KIND_OF"), b: term(2) },
        { a: term(3), r: rel("SYNONYM_OF"), b: term(4) },
      ]),
      NS,
    );
    const drawn = sparqlDrawn({ id: "f", ...st } as FrameData, false, true, NS);
    expect(edgesOf(drawn)).toEqual([
      ["_terms/1", "KIND_OF", "_terms/2"],
      ["_terms/3", "SYNONYM_OF", "_terms/4"],
    ]);
  });
});
