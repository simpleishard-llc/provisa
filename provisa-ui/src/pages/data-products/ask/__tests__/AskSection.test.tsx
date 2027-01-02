// Copyright (c) 2026 Kenneth Stott
// Canary: d3e46554-4260-4651-b949-08b2571b9ea9
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2180 (amended 2026-11-14, THE ASK ROW IS THE OWNER'S LIST): the section holds the questions
// the product's owner wrote, each with an optional saved query run as the reader's role; one the
// reader may not run says so and gives no rows.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "../../../../test-utils/render";
import type { ProductQuestion } from "../../../../api/dataProductQuestions";
import { AskSection } from "../AskSection";

const auth = vi.hoisted(() => ({ capabilities: [] as string[] }));
vi.mock("../../../../context/AuthContext", () => ({ useAuth: () => auth }));
const favorites = vi.hoisted(() => ({ held: [] as unknown[] }));
vi.mock("../../../../hooks/useFavorites", () => ({
  useFavorites: () => ({ favorites: favorites.held, error: "" }),
}));

const REVENUE = { question: "What is revenue by region?", query: "SELECT region FROM orders" };
const CHURN = { question: "Who is about to leave?", query: null };

interface Sent {
  url: string;
  method: string;
  body: Record<string, unknown> | null;
  role: string | null;
}
let sent: Sent[];
let held: ProductQuestion[];
let sqlAnswer: () => Response;

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
const rows = () =>
  json(200, { data: { sql: [{ region: "North" }, { region: "South" }] }, columns: ["region"] });

beforeEach(() => {
  sent = [];
  held = [REVENUE, CHURN];
  sqlAnswer = rows;
  auth.capabilities = [];
  favorites.held = [];
  window.localStorage.clear();
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const body = init?.body ? JSON.parse(String(init.body)) : null;
      const role = new Headers(init?.headers).get("X-Provisa-Role");
      sent.push({ url: String(url), method: init?.method ?? "GET", body, role });
      if (String(url).includes("/data/sql")) return sqlAnswer();
      if (init?.method === "PUT") held = body.questions;
      return json(200, { questions: held });
    }),
  );
});

const onLoaded = vi.fn();
const section = (canEdit = false, actingRole: string | null = "analyst") => (
  <AskSection productId="core" canEdit={canEdit} actingRole={actingRole} onLoaded={onLoaded} />
);
const runs = () => sent.filter((s) => s.url.includes("/data/sql"));

describe("a product's questions, as a reader", () => {
  it("lists them in the owner's order, each query shown, and runs none until asked", async () => {
    render(section());
    expect(await screen.findByTestId("data-product-question-0")).toHaveTextContent(
      REVENUE.question,
    );
    expect(screen.getByTestId("data-product-question-0-query")).toHaveTextContent(REVENUE.query);
    expect(screen.getByTestId("data-product-question-1")).toHaveTextContent(CHURN.question);
    expect(screen.queryByTestId("data-product-question-1-run")).toBeNull();
    expect(runs()).toEqual([]);
    expect(onLoaded).toHaveBeenCalledWith([REVENUE, CHURN]);
    expect(screen.queryByTestId("data-product-questions-edit")).toBeNull();
  });

  it("runs a saved query as the reader's role and shows its rows", async () => {
    render(section());
    fireEvent.click(await screen.findByTestId("data-product-question-0-run"));
    expect(await screen.findByText("North")).toBeInTheDocument();
    expect(screen.getByText("South")).toBeInTheDocument();
    expect(runs().map((r) => [r.body, r.role])).toEqual([[{ sql: REVENUE.query }, "analyst"]]);
  });

  it("says a query the reader may not run is one, and gives no rows", async () => {
    sqlAnswer = () => json(403, { detail: "orders is not visible to analyst" });
    render(section());
    fireEvent.click(await screen.findByTestId("data-product-question-0-run"));
    const refused = await screen.findByTestId("data-product-question-0-refused");
    expect(refused).toHaveTextContent("Your role may not run this question's query");
    expect(refused).toHaveTextContent("orders is not visible to analyst");
    expect(screen.queryByTestId("data-product-question-rows")).toBeNull();
  });

  it("shows a query that fails as an error, not as a refusal", async () => {
    sqlAnswer = () => json(400, { detail: "no such function" });
    render(section());
    fireEvent.click(await screen.findByTestId("data-product-question-0-run"));
    expect(await screen.findByTestId("data-product-question-0-error")).toHaveTextContent(
      "no such function",
    );
    expect(screen.queryByTestId("data-product-question-0-refused")).toBeNull();
    expect(screen.queryByTestId("data-product-question-rows")).toBeNull();
  });

  it("drops the rows read as one role when another acts", async () => {
    const view = render(section());
    fireEvent.click(await screen.findByTestId("data-product-question-0-run"));
    await screen.findByText("North");
    view.rerender(section(false, "viewer"));
    expect(screen.queryByText("North")).toBeNull();
  });

  it("offers the chat for a question with no query only to who may chat", async () => {
    const view = render(section());
    await screen.findByTestId("data-product-question-1");
    expect(screen.queryByTestId("data-product-question-1-chat")).toBeNull();
    view.unmount();
    auth.capabilities = ["chat"];
    render(section());
    expect(await screen.findByTestId("data-product-question-1-chat")).toHaveAttribute(
      "href",
      "/explore",
    );
    expect(screen.queryByTestId("data-product-question-0-chat")).toBeNull();
  });

  it("says when there are none", async () => {
    held = [];
    render(section());
    expect(await screen.findByTestId("data-product-questions-empty")).toHaveTextContent(
      "Whoever may edit this product writes its questions.",
    );
    expect(screen.queryByTestId("data-product-questions-empty-action")).toBeNull();
  });
});

describe("a product's questions, as who may edit it", () => {
  const edit = async () => {
    render(section(true));
    fireEvent.click(await screen.findByTestId("data-product-questions-edit"));
  };
  const type = (testId: string, value: string) =>
    fireEvent.change(screen.getByTestId(testId), { target: { value } });
  const save = () => fireEvent.click(screen.getByTestId("data-product-questions-save"));
  const puts = () => sent.filter((s) => s.method === "PUT");

  it("saves the whole list: one added, one changed, one removed", async () => {
    await edit();
    fireEvent.click(screen.getByTestId("data-product-question-remove-1"));
    type("data-product-question-query-0", "SELECT 1");
    fireEvent.click(screen.getByTestId("data-product-question-add"));
    type("data-product-question-text-1", "What is new?");
    save();
    await waitFor(() => expect(puts()).toHaveLength(1));
    const saved = [
      { question: REVENUE.question, query: "SELECT 1" },
      { question: "What is new?", query: null },
    ];
    expect(puts()[0].body).toEqual({ questions: saved });
    expect(await screen.findByTestId("data-product-question-1")).toHaveTextContent("What is new?");
    expect(onLoaded).toHaveBeenLastCalledWith(saved);
  });

  it("writes the first from the empty section", async () => {
    held = [];
    render(section(true));
    fireEvent.click(await screen.findByTestId("data-product-questions-empty-action"));
    type("data-product-question-text-0", CHURN.question);
    save();
    await waitFor(() => expect(puts().map((p) => p.body)).toEqual([{ questions: [CHURN] }]));
  });

  it("saves no question without words", async () => {
    await edit();
    type("data-product-question-text-0", "  ");
    save();
    expect(await screen.findByText("Required")).toBeInTheDocument();
    expect(puts()).toEqual([]);
  });

  it("takes a query from the owner's SQL favorites", async () => {
    favorites.held = [
      { id: 7, kind: "query", label: "By region", language: "sql", text: "SELECT 7" },
      { id: 8, kind: "query", label: "As Cypher", language: "cypher", text: "MATCH (n) RETURN n" },
    ];
    await edit();
    fireEvent.click(screen.getByTestId("data-product-question-favorite-1"));
    fireEvent.click(await screen.findByRole("option", { name: "By region" }));
    expect(screen.queryAllByText("As Cypher")).toEqual([]);
    expect(screen.getByTestId("data-product-question-query-1")).toHaveValue("SELECT 7");
  });
});
