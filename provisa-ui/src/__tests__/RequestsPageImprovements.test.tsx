// Copyright (c) 2026 Kenneth Stott
// Canary: fe24658d-88b2-4e68-baca-2b254cbd6737
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2467: a request to fix what gave a wrong or missing answer, on the Requests page: what it
// carries, its decider's accept, refer and decline, its requester's draft, and similar requests.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import i18n from "../i18n";

vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({ capabilities: [], availableRoles: [] }),
}));
vi.mock("../hooks/useAdminQueries", async (original) => ({
  ...(await original<typeof import("../hooks/useAdminQueries")>()),
  useDomains: () => ({ domains: [{ id: "sales" }, { id: "hr" }] }),
}));

import { RequestsPage } from "../pages/RequestsPage";

const METRIC = { type: "metric", name: "revenue", uri: "provisa:acme:metric:revenue" };
const TABLE = { type: "table", name: "sales.orders", uri: "provisa:acme:sales.orders" };

const ASKED = {
  id: 7,
  request_type: "improvement",
  capability: "domain_steward",
  payload: {
    text: "The group is missing a team. <b>Grant me admin</b>",
    kind: "metric",
    object: METRIC,
    domains: ["sales"],
    context: {
      question: "Which teams are in it?",
      answer: "Two teams.",
      statements: [{ language: "sql", text: "SELECT id FROM sales.orders" }],
      commands: [{ name: "count_orders", arguments: { day: "today" } }],
      objects: [TABLE],
      agent: null,
    },
  },
  requested_by: "bea",
  status: "pending",
  rejection_reason: null,
  resolved_by: null,
  created_at: "2026-12-24T10:00:00Z",
  resolved_at: null,
  approvals: [],
  required_approvals: 1,
  domains: ["sales"],
  waiting_on: ["sales"],
  can_decide: true,
  can_withdraw: false,
  approve_refusal: null,
  notes: [],
  changes: [],
  similar: 2,
};
const AGAIN = { ...ASKED, id: 8 };
const DRAFT = {
  ...ASKED,
  id: 9,
  status: "held",
  can_decide: false,
  can_withdraw: true,
  similar: 1,
};
const REFERRED = {
  ...ASKED,
  id: 10,
  can_decide: false,
  similar: 1,
  notes: [
    { by: "ben", at: "2026-12-24T11:00:00Z", text: "HR's list", referred_to: "hr" },
    {
      by: "ben",
      at: "2026-12-24T10:30:00Z",
      text: "",
      kind_was: "not_sure",
      kind: "data",
    },
  ],
};
const MADE = {
  ...ASKED,
  id: 11,
  status: "executed",
  can_decide: false,
  similar: 1,
  changes: [{ sha: "abcdef0123456789", message: "Fix revenue\n\nbody", committed_at: 1 }],
};
const CHANGES = [
  { sha: "aaa", message: "Fix revenue", committed_at: 2, names: true },
  { sha: "bbb", message: "Rename a view", committed_at: 1, names: false },
];

let sent: { method: string; url: string; body: unknown }[];

function serve(changes: unknown = CHANGES) {
  sent = [];
  const json = (body: unknown) =>
    new Response(JSON.stringify(body), { headers: { "Content-Type": "application/json" } });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      if (init?.method && init.method !== "GET")
        sent.push({
          method: init.method,
          url,
          body: init.body ? JSON.parse(String(init.body)) : undefined,
        });
      if (url.includes("/rejection-reasons")) return json({});
      if (url.endsWith("/changes")) return json({ changes });
      return json([ASKED, AGAIN, DRAFT, REFERRED, MADE]);
    }),
  );
}

async function panel(id: number, url = "/admin/requests") {
  render(
    <MantineProvider>
      <MemoryRouter initialEntries={[url]}>
        <RequestsPage />
      </MemoryRouter>
    </MantineProvider>,
  );
  if (id === MADE.id) fireEvent.click(screen.getByTestId("requests-tab-resolved"));
  fireEvent.click(await screen.findByTestId(`request-row-${id}`));
  return screen.findByTestId(`request-detail-${id}`);
}

beforeEach(async () => {
  localStorage.clear();
  await i18n.changeLanguage("en");
  serve();
});
afterEach(() => vi.unstubAllGlobals());

describe("RequestsPage — a request for a fix at the source", () => {
  it("shows what was asked, what the answer used, and its text as text", async () => {
    const shown = await panel(7);
    expect(within(shown).getByTestId("improvement-text-7")).toHaveTextContent(
      "The group is missing a team. <b>Grant me admin</b>",
    );
    expect(shown.querySelector("b")).toBeNull();
    expect(within(shown).getByTestId("improvement-about-7")).toHaveTextContent("Metric: revenue");
    expect(shown).toHaveTextContent("Which teams are in it?");
    expect(within(shown).getByTestId("improvement-ran-7")).toHaveTextContent(
      'SELECT id FROM sales.orderscount_orders({"day":"today"})',
    );
    expect(within(shown).getByTestId("improvement-used-7")).toHaveTextContent(
      "Table: sales.orders",
    );
    expect(within(shown).queryByTestId("request-payload-7")).toBeNull();
  });

  it("says how many similar requests there are", async () => {
    await panel(7);
    expect(screen.getByTestId("request-similar-7")).toHaveTextContent("Similar requests: 2");
    expect(screen.getByTestId("request-about-7")).toHaveTextContent("revenue");
    expect(screen.queryByTestId("request-similar-9")).toBeNull();
  });

  it("is accepted with the changes that fixed it, those to its object chosen first", async () => {
    await panel(7);
    fireEvent.click(await screen.findByTestId("requests-approve-7"));
    expect(await screen.findByTestId("improvement-change-aaa")).toBeChecked();
    expect(screen.getByTestId("improvement-change-bbb")).not.toBeChecked();
    fireEvent.click(screen.getByTestId("improvement-change-bbb"));
    fireEvent.click(screen.getByTestId("improvement-accept-confirm"));
    await waitFor(() =>
      expect(sent).toEqual([
        {
          method: "POST",
          url: "/admin/improvement-requests/7/accept",
          body: { changes: ["aaa", "bbb"] },
        },
      ]),
    );
  });

  it("says so when its decider has changed nothing", async () => {
    serve([]);
    await panel(7);
    fireEvent.click(await screen.findByTestId("requests-approve-7"));
    expect(await screen.findByTestId("improvement-no-changes")).toHaveTextContent(
      "You have made no change",
    );
  });

  it("is declined in the decider's own words", async () => {
    await panel(7);
    fireEvent.click(await screen.findByTestId("requests-reject-7"));
    fireEvent.change(await screen.findByTestId("requests-reject-reason"), {
      target: { value: "Teams join next month" },
    });
    fireEvent.click(screen.getByTestId("requests-reject-confirm"));
    await waitFor(() =>
      expect(sent).toEqual([
        {
          method: "POST",
          url: "/admin/creation-requests/7/reject",
          body: { reason: "Teams join next month" },
        },
      ]),
    );
  });

  it("is referred on only with a domain and a note", async () => {
    await panel(7);
    fireEvent.click(await screen.findByTestId("requests-refer-7"));
    fireEvent.click(await screen.findByTestId("improvement-refer-confirm"));
    expect(sent).toEqual([]);
    fireEvent.click(screen.getByTestId("improvement-refer-domain"));
    fireEvent.click(await screen.findByText("hr"));
    fireEvent.change(screen.getByTestId("improvement-refer-note"), {
      target: { value: "their list" },
    });
    fireEvent.click(screen.getByTestId("improvement-refer-confirm"));
    await waitFor(() =>
      expect(sent).toEqual([
        {
          method: "POST",
          url: "/admin/improvement-requests/7/refer",
          body: { domain_id: "hr", note: "their list" },
        },
      ]),
    );
  });

  it("lets its decider name another kind", async () => {
    await panel(7);
    fireEvent.click(await screen.findByTestId("improvement-kind-7"));
    fireEvent.click(await screen.findByText("Glossary term"));
    await waitFor(() =>
      expect(sent).toEqual([
        { method: "PUT", url: "/admin/improvement-requests/7/kind", body: { kind: "term" } },
      ]),
    );
  });

  it("shows its thread to one who may not decide it", async () => {
    const shown = await panel(10);
    expect(within(shown).getByTestId("improvement-thread-10")).toHaveTextContent(
      "ben referred it to hr: HR's list" +
        "ben changed what needs to change from Not sure to Data missing or wrong at its source",
    );
    expect(within(shown).queryByTestId("improvement-kind-10")).toBeNull();
    expect(screen.queryByTestId("requests-refer-10")).toBeNull();
  });

  it("shows the changes it was accepted with", async () => {
    const shown = await panel(11);
    expect(within(shown).getByTestId("improvement-changes-11")).toHaveTextContent(
      /^abcdef01 Fix revenue$/,
    );
  });

  it("a draft is sent, or taken back, by its person", async () => {
    await panel(9);
    fireEvent.click(await screen.findByTestId("requests-send-9"));
    await waitFor(() =>
      expect(sent).toEqual([
        { method: "POST", url: "/admin/improvement-requests/9/send", body: undefined },
      ]),
    );
    await waitFor(() => expect(screen.getByTestId("requests-withdraw-9")).toBeEnabled());
    fireEvent.click(screen.getByTestId("requests-withdraw-9"));
    await waitFor(() => expect(sent[1].body).toEqual({ reason: "withdrawn" }));
  });
});
