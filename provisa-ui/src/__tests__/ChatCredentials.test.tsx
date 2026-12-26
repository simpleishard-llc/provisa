// Copyright (c) 2026 Kenneth Stott
// Canary: bcfa3d09-6794-404d-9176-c97edf638895
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2457: the credentials form Polly opens. What is typed in it is in one request, the one to the
// secrets endpoint, and nowhere else: not in the conversation, not in what goes back to the model,
// not in the browser's storage or console.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "../test-utils/render";
import { ChatPanel } from "../components/ChatPanel";
import type { CredentialsForm } from "../mcp/clientTools";

vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({ role: { id: "analyst" }, selectedRoles: [{ id: "analyst" }] }),
}));
vi.mock("../api/mcpChat", () => ({
  fetchMcpChatStatus: async () => ({ configured: true, reason: "" }),
}));
const signInSource = vi.fn();
vi.mock("../lib/sourceSignIn", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../lib/sourceSignIn")>()),
  signInSource: (...args: unknown[]) => signInSource(...args),
}));

const MARKER = "zq7-Marker/9f3!";
const FORM: CredentialsForm = {
  org_id: "acme",
  source_id: "sales_pg",
  type_label: "PostgreSQL",
  hosts: ["db.example.com"],
  vaults: ["org"],
  fields: [{ name: "password", secret_name: "SALES_PG_PASSWORD" }],
  sign_in: null,
};

function sse(events: Record<string, unknown>[]): Response {
  return new Response(events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join(""));
}

const saved = (name: string, vault = "secret") =>
  new Response(JSON.stringify({ name, reference: `\${${vault}:${name}}`, hosts: FORM.hosts }));
const exists = (hosts: string[] | null, stops: { place: string; sends_to: string[] }[] = []) =>
  new Response(
    JSON.stringify({
      code: "secrets.exists",
      detail: "exists",
      params: { name: "N", hosts, stops },
    }),
    { status: 409 },
  );

let requests: { url: string; method: string; body: string }[];
let answers: Response[];
let printed: string[];

beforeEach(() => {
  requests = [];
  printed = [];
  signInSource.mockReset();
  for (const level of ["log", "info", "warn", "error", "debug"] as const) {
    vi.spyOn(console, level).mockImplementation((...args) => void printed.push(args.join(" ")));
  }
});
afterEach(() => vi.restoreAllMocks());

/** Open the form as Polly's call does; `secrets` are the secrets endpoint's answers in order. */
async function open(form: CredentialsForm, secrets: Response[], ...more: CredentialsForm[]) {
  answers = secrets;
  const calls = [form, ...more].map((input, i) => ({
    id: `c${i + 1}`,
    name: "request_credentials",
    input,
  }));
  let turns = 0;
  vi.spyOn(globalThis, "fetch").mockImplementation(async (url, init) => {
    requests.push({
      url: String(url),
      method: init?.method ?? "GET",
      body: String(init?.body ?? ""),
    });
    if (String(url).includes("secrets")) return answers.shift()!;
    turns += 1;
    return turns === 1
      ? sse([
          {
            type: "awaiting_client_tools",
            assistant_content: calls.map((call) => ({ type: "tool_use", ...call })),
            server_tool_results: [],
            pending: calls,
          },
          { type: "done" },
        ])
      : sse([{ type: "text", text: "Understood." }, { type: "done" }]);
  });
  render(<ChatPanel />);
  fireEvent.click(screen.getByTestId("chat-panel-toggle"));
  const prompt = await screen.findByPlaceholderText(/Ask me a question/);
  fireEvent.change(prompt, { target: { value: "add postgres" } });
  fireEvent.keyDown(prompt, { key: "Enter" });
  await screen.findByTestId("chat-credentials");
}

const type = (field: string, value: string) =>
  fireEvent.change(screen.getByTestId(`chat-credentials-value-${field}`), { target: { value } });
const press = (what: string) => fireEvent.click(screen.getByTestId(`chat-credentials-${what}`));

/** What Polly was told, once her turn resumed. */
async function toldToPolly(): Promise<{ success: boolean; message: string }> {
  await screen.findByText("Understood.");
  const chat = requests.filter((r) => !r.url.includes("secrets"));
  return JSON.parse(JSON.parse(chat.at(-1)!.body).messages.at(-1).content[0].content);
}

/** The marker is in the secrets endpoint's request `times` times, and nowhere else at all. */
function expectOnlyInTheVaultRequest(times: number) {
  const holding = requests.filter((r) => r.url.includes(MARKER) || r.body.includes(MARKER));
  expect(holding).toHaveLength(times);
  for (const r of holding) {
    expect(r.method).toBe("PUT");
    expect(r.url).toMatch(/\/admin\/orgs\/acme\/(my-)?secrets\//);
    expect(r.url).not.toContain(MARKER);
  }
  expect(document.body.innerHTML).not.toContain(MARKER);
  expect(JSON.stringify({ ...localStorage }) + JSON.stringify({ ...sessionStorage })).not.toContain(
    MARKER,
  );
  expect(printed.join("\n")).not.toContain(MARKER);
}

describe("the credentials form", () => {
  it("states what it is for, where the credential goes, where it is kept and its name", async () => {
    await open(FORM, []);
    expect(screen.getByRole("dialog")).toHaveTextContent("Credentials for PostgreSQL");
    expect(screen.getByTestId("chat-credentials-source")).toHaveTextContent("sales_pg");
    expect(screen.getByTestId("chat-credentials-hosts")).toHaveTextContent("db.example.com");
    expect(screen.getByTestId("chat-credentials-vault")).toHaveTextContent(/organization/);
    expect(screen.getByTestId("chat-credentials-name-password")).toHaveValue("SALES_PG_PASSWORD");
    expect(screen.getByTestId("chat-credentials-value-password")).toHaveAttribute(
      "type",
      "password",
    );
  });

  it("sends the value to the vault alone and tells Polly the reference", async () => {
    await open(FORM, [saved("SALES_PG_PASSWORD")]);
    type("password", MARKER);
    press("save");
    const told = await toldToPolly();
    expect(told.success).toBe(true);
    expect(told.message).toContain("password: ${secret:SALES_PG_PASSWORD}");
    const [put] = requests.filter((r) => r.method === "PUT");
    expect(JSON.parse(put.body)).toEqual({
      value: MARKER,
      description: "sales_pg (PostgreSQL)",
      hosts: ["db.example.com"],
      replace: false,
    });
    expectOnlyInTheVaultRequest(1);
    expect(screen.queryByTestId("chat-credentials")).not.toBeInTheDocument();
  });

  it("sends nothing when the user cancels, and Polly is told so", async () => {
    await open(FORM, []);
    type("password", MARKER);
    fireEvent.click(screen.getByRole("button", { name: /^Cancel/ }));
    expect(await toldToPolly()).toEqual({ success: false, message: "Cancelled by the user." });
    expectOnlyInTheVaultRequest(0);
  });

  it("replaces a secret that exists only once asked, naming it and where it goes", async () => {
    await open(FORM, [exists(["old.example"]), saved("SALES_PG_PASSWORD")]);
    type("password", MARKER);
    press("save");
    const asked = await screen.findByTestId("chat-credentials-exists");
    expect(asked).toHaveTextContent("SALES_PG_PASSWORD");
    expect(asked).toHaveTextContent("old.example");
    expect(asked).toHaveTextContent("db.example.com");
    expect(requests.filter((r) => r.method === "PUT")).toHaveLength(1);
    press("replace");
    await toldToPolly();
    const puts = requests.filter((r) => r.method === "PUT").map((r) => JSON.parse(r.body).replace);
    expect(puts).toEqual([false, true]);
    expectOnlyInTheVaultRequest(2);
  });

  it("says which other uses stop before a secret is replaced", async () => {
    const stops = [{ place: "sources reports (prod)", sends_to: ["other.example"] }];
    await open(FORM, [exists(["old.example"], stops), saved("SALES_PG_PASSWORD")]);
    type("password", MARKER);
    press("save");
    const said = await screen.findByTestId("chat-credentials-stops");
    expect(said).toHaveTextContent("sources reports (prod) (other.example)");
    expect(screen.getByTestId("chat-credentials-exists")).toHaveTextContent(
      "holds the new value to db.example.com alone",
    );
  });

  it("saves under another name instead of replacing", async () => {
    await open(FORM, [exists(null), saved("PG_TWO")]);
    type("password", MARKER);
    press("save");
    await screen.findByTestId("chat-credentials-exists");
    fireEvent.change(screen.getByTestId("chat-credentials-name-password"), {
      target: { value: "PG_TWO" },
    });
    press("save");
    expect((await toldToPolly()).message).toContain("${secret:PG_TWO}");
    const last = requests.filter((r) => r.method === "PUT").at(-1)!;
    expect(last.url).toContain("/secrets/PG_TWO");
    expect(JSON.parse(last.body).replace).toBe(false);
  });

  it("stays open on a refusal and says why, without the value", async () => {
    const refused = new Response(JSON.stringify({ detail: "No right to save it" }), {
      status: 403,
    });
    await open(FORM, [refused]);
    type("password", MARKER);
    press("save");
    expect(await screen.findByTestId("chat-credentials-problem")).toHaveTextContent(
      "No right to save it",
    );
    fireEvent.click(screen.getByRole("button", { name: /^Cancel/ }));
    expect((await toldToPolly()).success).toBe(false);
    expectOnlyInTheVaultRequest(1);
  });

  it("lets the user choose the vault where both are allowed", async () => {
    await open({ ...FORM, vaults: ["org", "user"] }, [saved("SALES_PG_PASSWORD", "user")]);
    fireEvent.click(screen.getByLabelText("Personal"));
    type("password", MARKER);
    press("save");
    expect((await toldToPolly()).message).toContain("${user:SALES_PG_PASSWORD}");
    expect(requests.find((r) => r.method === "PUT")!.url).toContain("/my-secrets/");
  });

  it("shows the sign-in button in place of the fields for a source that signs in", async () => {
    signInSource.mockResolvedValue({ source_id: "mail", account: "me@example.com" });
    const sign_in = { kind: "google_workspace", account: "me@example.com", mapping: {} };
    await open(
      { ...FORM, source_id: "mail", type_label: "Google Workspace", fields: [], sign_in },
      [],
    );
    expect(screen.queryByTestId("chat-credentials-save")).not.toBeInTheDocument();
    press("sign-in");
    expect((await toldToPolly()).message).toBe("Signed in. Account: me@example.com");
    expect(signInSource).toHaveBeenCalledWith({
      source_id: "mail",
      kind: "google_workspace",
      account: "me@example.com",
      mapping: {},
    });
  });

  it("signs QuickBooks in with the reference of the secret just saved, never its value", async () => {
    signInSource.mockResolvedValue({ source_id: "books", account: "123" });
    const sign_in = {
      kind: "quickbooks",
      account: "",
      mapping: {},
      client_id: "id",
      client_secret_field: "password",
    };
    await open({ ...FORM, sign_in }, [saved("SALES_PG_PASSWORD")]);
    type("password", MARKER);
    press("save");
    await screen.findByTestId("chat-credentials-sign-in");
    press("sign-in");
    await toldToPolly();
    await waitFor(() => expect(signInSource).toHaveBeenCalledOnce());
    expect(signInSource.mock.calls[0][0].client).toEqual({
      client_id: "id",
      client_secret: "${secret:SALES_PG_PASSWORD}",
    });
    expectOnlyInTheVaultRequest(1);
  });

  it("asks for each source of one turn in a form of its own", async () => {
    const two = {
      ...FORM,
      source_id: "two",
      hosts: ["two.example"],
      fields: [{ name: "password", secret_name: "TWO_PASSWORD" }],
    };
    await open(FORM, [saved("SALES_PG_PASSWORD"), saved("TWO_PASSWORD")], two);
    type("password", MARKER);
    press("save");
    await waitFor(() =>
      expect(screen.getByTestId("chat-credentials-hosts")).toHaveTextContent("two.example"),
    );
    expect(screen.getByTestId("chat-credentials-value-password")).toHaveValue("");
    expect(screen.getByTestId("chat-credentials-name-password")).toHaveValue("TWO_PASSWORD");
    type("password", "second");
    press("save");
    await screen.findByText("Understood.");
    const told = JSON.parse(requests.filter((r) => !r.url.includes("secrets")).at(-1)!.body);
    const results = told.messages.at(-1).content.map((c: { content: string }) => c.content);
    expect(results[0]).toContain("${secret:SALES_PG_PASSWORD}");
    expect(results[1]).toContain("${secret:TWO_PASSWORD}");
    expect(results[1]).not.toContain("SALES_PG");
  });
});
