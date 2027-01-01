// Copyright (c) 2026 Kenneth Stott
// Canary: 2d2bda3d-511c-4ade-8c32-4677161d789e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1579: the front server's 503 for a server that is starting never reaches a page as JSON. A
// read waits and is sent again by itself; a write is sent once and fails with the translated
// sentence, which is also shown app-wide until the server is back.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, render, screen, waitFor } from "../test-utils/render";

vi.mock("../lib/firebase", () => ({ currentFirebaseToken: async () => null }));
vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({
    role: { id: "analyst" },
    selectedRoles: [{ id: "analyst" }],
    actingRoles: "analyst",
  }),
}));
const checkedDomains = vi.hoisted(() => new Set<string>(["pet-store"]));
vi.mock("../context/DomainFilterContext", () => ({
  useDomainFilter: () => ({
    checkedDomains,
    domains: [],
    domainsEnabled: true,
    domainsPending: false,
  }),
}));
vi.mock("../hooks/useAdminQueries", () => ({
  useDomains: () => ({ domains: [{ id: "pet-store", description: "Pet store" }] }),
  useTables: () => ({ tables: [] }),
  useAllRelationships: () => ({ relationships: [] }),
}));

import i18n from "../i18n";
import { anonymousFetch, installAuthFetch } from "../lib/authFetch";
import { isRead, resetServerStarting } from "../lib/serverStarting";
import { resetServerReachability } from "../lib/serverReachability";
import { resetEngineWake } from "../lib/engineWake";
import { ServerStartingBanner } from "../components/ServerStartingBanner";
import { JsonApiPage } from "../pages/JsonApiPage";

const SENTENCE = "The environment is starting. It will be ready in about five minutes.";

/** The answer terraform/gcp-saas/front-door/proxy.py gives a fetch. */
function starting(code = "front_door.coordinator_waking"): Response {
  return new Response(
    JSON.stringify({
      detail: SENTENCE,
      code,
      params: { retry_after_seconds: 120 },
      retry_after_seconds: 120,
    }),
    { status: 503, headers: { "content-type": "application/json" } },
  );
}

const OPENS_AT = "2026-12-26T14:30+00:00";
function outOfHours(): Response {
  return new Response(
    JSON.stringify({
      detail: "It opens again at about 14:30 UTC.",
      code: "front_door.coordinator_out_of_hours",
      params: { opens_at: OPENS_AT, retry_after_seconds: 7200 },
      retry_after_seconds: 7200,
    }),
    { status: 503, headers: { "content-type": "application/json" } },
  );
}
/** `OPENS_AT` on the reader's own clock. */
const opensAt = (lng: string) =>
  new Intl.DateTimeFormat(lng, { dateStyle: "medium", timeStyle: "short" }).format(
    new Date(OPENS_AT),
  );

let answerWhileAway: () => Response;
let away: boolean;
let sent: string[];
let nativeFetch: typeof window.fetch;

const served = (): string[] => sent.filter((url) => !url.endsWith("/health"));
const advance = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  localStorage.clear();
  away = true;
  answerWhileAway = () => starting();
  sent = [];
  nativeFetch = window.fetch;
  window.fetch = vi.fn(async (input: RequestInfo | URL) => {
    sent.push(String(input));
    return away
      ? answerWhileAway()
      : new Response('{"answer":1}', {
          status: 200,
          headers: { "content-type": "application/json" },
        });
  }) as typeof window.fetch;
  installAuthFetch();
});

afterEach(async () => {
  resetServerStarting();
  resetServerReachability();
  resetEngineWake();
  window.fetch = nativeFetch;
  vi.useRealTimers();
  await i18n.changeLanguage("en");
});

const post = (body: unknown): RequestInit => ({ method: "POST", body: JSON.stringify(body) });

describe("REQ-1579 a server that is starting", () => {
  it.each([[null], ["a-token"]])("a read waits and is sent again (bearer: %s)", async (token) => {
    if (token) localStorage.setItem("provisa_token", token);
    const answer = window.fetch("/data/jsonapi/pets/pet");
    await advance(11_000);
    // /health answered by the front server is not the server's own answer.
    expect(sent.filter((u) => u.endsWith("/health")).length).toBeGreaterThan(1);
    expect(served()).toHaveLength(1);
    away = false;
    await advance(5_000);
    expect(await (await answer).json()).toEqual({ answer: 1 });
    expect(served()).toHaveLength(2);
  });

  it("reads that wait together share one probe", async () => {
    const answers = [window.fetch("/a"), window.fetch("/b"), window.fetch("/c")];
    await advance(5_500);
    expect(sent.filter((u) => u.endsWith("/health"))).toHaveLength(1);
    away = false;
    await advance(5_000);
    await Promise.all(answers);
    expect(served()).toHaveLength(6);
  });

  it("a write is sent once, and fails with the translated sentence", async () => {
    await i18n.changeLanguage("de");
    const said = i18n.t("serverErrors.front_door.coordinator_waking");
    expect(said).not.toBe(SENTENCE);
    const failure: unknown = await window
      .fetch("/data/graphql", post({ query: "mutation { insertPet { id } }" }))
      .catch((e: unknown) => e);
    expect(String(failure)).toBe(said);
    away = false;
    await advance(20_000);
    expect(served()).toEqual(["/data/graphql"]);
  });

  it("a read stopped while it waits is not sent again", async () => {
    const stop = new AbortController();
    const answer = window.fetch("/data/domains", { signal: stop.signal });
    const failure = answer.catch((e: unknown) => e);
    await advance(1_000);
    stop.abort();
    expect(((await failure) as DOMException).name).toBe("AbortError");
    away = false;
    await advance(10_000);
    expect(served()).toHaveLength(1);
  });

  it("leaves any other 503, and a request that carries no login, as they are", async () => {
    const other = { code: "data.source_being_rebuilt", detail: "Wait." };
    expect((await anonymousFetch("/public/demos/x/status")).status).toBe(503);
    window.fetch = vi.fn(
      async () => new Response(JSON.stringify(other), { status: 503 }),
    ) as typeof window.fetch;
    installAuthFetch();
    expect(await (await window.fetch("/data/domains")).json()).toEqual(other);
  });

  it("the notice says the sentence while the server is away, and goes when it is back", async () => {
    render(<ServerStartingBanner />);
    expect(screen.queryByTestId("server-starting-banner")).toBeNull();
    const answer = window.fetch("/data/domains");
    expect(await screen.findByTestId("server-starting-banner")).toHaveTextContent(SENTENCE);
    away = false;
    await advance(5_000);
    await answer;
    await waitFor(() => expect(screen.queryByTestId("server-starting-banner")).toBeNull());
  });

  it("the JSON:API explorer shows no JSON, and finishes by itself when the server is back", async () => {
    URL.createObjectURL = vi.fn(() => "blob:spec");
    URL.revokeObjectURL = vi.fn();
    const saved = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    render(
      <>
        <ServerStartingBanner />
        <JsonApiPage />
      </>,
    );
    screen.getByTestId("jsonapi-spec-download").click();
    expect(await screen.findByText(SENTENCE)).toBeInTheDocument();
    expect(document.body.textContent).not.toContain("retry_after_seconds");
    away = false;
    await advance(5_000);
    await waitFor(() => expect(saved).toHaveBeenCalledTimes(1));
    expect(screen.queryByText(SENTENCE)).toBeNull();
    saved.mockRestore();
  });
});

describe("REQ-1579 a server past the day's hours", () => {
  beforeEach(() => {
    answerWhileAway = outOfHours;
  });

  it.each(["en", "de"])("a read fails at once with the opening time (%s)", async (lng) => {
    await i18n.changeLanguage(lng);
    const failure: unknown = await window.fetch("/data/domains").catch((e: unknown) => e);
    expect(String(failure)).toContain(opensAt(lng));
    expect(String(failure)).not.toContain("UTC");
    await advance(30_000);
    // Neither sent again nor asked after: nothing is starting.
    expect(sent).toEqual(["/data/domains"]);
  });

  it("a read waiting for a start fails when the hours run out meanwhile", async () => {
    answerWhileAway = () => starting();
    const failure = window.fetch("/data/domains").catch((e: unknown) => e);
    await advance(1_000);
    answerWhileAway = outOfHours;
    await advance(5_000);
    expect(String(await failure)).toContain(opensAt("en"));
    expect(served()).toHaveLength(1);
  });

  it("the JSON:API explorer and the notice say it, until the server answers again", async () => {
    render(
      <>
        <ServerStartingBanner />
        <JsonApiPage />
      </>,
    );
    screen.getByTestId("jsonapi-spec-download").click();
    await waitFor(() => expect(screen.getAllByText(/It opens again at about/)).toHaveLength(2));
    expect(document.body.textContent).not.toContain("opens_at");
    away = false;
    await act(async () => {
      await window.fetch("/data/domains");
    });
    expect(screen.queryByTestId("server-starting-banner")).toBeNull();
  });
});

describe("REQ-1579 what is sent again", () => {
  const read = (url: string, body: unknown) =>
    isRead(url, "POST", typeof body === "string" ? body : JSON.stringify(body));

  it.each([
    ["/admin/graphql", { query: "query TablesQuery { tables { id } }" }],
    ["/data/graphql", { query: "{ pets { id } }" }],
    ["/data/sql", { sql: "-- pets\nSELECT * FROM pets; WITH a AS (SELECT 1) SELECT * FROM a;" }],
    ["/data/cypher?domains=x", { query: "MATCH (p:Pet) RETURN p" }],
    ["/data/sparql", "SELECT ?s WHERE { ?s ?p ?o }"],
    ["/data/grpc/Pet", { limit: 10 }],
    ["/data/sql/convert", { sql: "SELECT 1" }],
  ])("%s %j is a read", (url, body) => {
    expect(read(url, body)).toBe(true);
  });

  it.each([
    ["/admin/graphql", { query: "mutation Save { save { ok } }" }],
    ["/data/graphql", { query: "not graphql {" }],
    ["/data/sql", { sql: "WITH w AS (INSERT INTO pets VALUES (1) RETURNING id) SELECT * FROM w" }],
    ["/data/sql", { sql: "SELECT 1; DELETE FROM pets" }],
    ["/data/sql", { sql: "CALL provisa.refresh('x')" }],
    ["/data/sql", { sql: "VACUUM" }],
    ["/data/cypher", { query: "MATCH (p:Pet) SET p.name = 'x' RETURN p" }],
    ["/data/cypher", { query: "MATCH (a)-->(b) RETURN gds.graph.project('g', a, b)" }],
    ["/data/sparql", "INSERT DATA { <a> <b> <c> }"],
    ["/data/grpc-command/analyst", { name: "x" }],
    ["/admin/mcp/chat", { messages: [] }],
    ["/admin/sources", { id: "x" }],
  ])("%s %j is not known to be one", (url, body) => {
    expect(read(url, body)).toBe(false);
  });

  it("no DELETE, PUT or PATCH is", () => {
    for (const method of ["DELETE", "PUT", "PATCH"]) expect(isRead("/x", method, "{}")).toBe(false);
  });
});
