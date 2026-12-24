// Copyright (c) 2026 Kenneth Stott
// Canary: ab90ee98-f886-4b7b-81bb-1a991cfdbba7
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.
// REQ-2457: a question the screen puts to the person is answered by the person. No step of Polly's
// presses, chooses, fills or leaves a confirmation, whichever it is; here on the real Sources page,
// where a save sends a secret kept for one host to another, and on the shared confirmation.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import { fireEvent, render, screen, waitFor } from "../test-utils/render";
import { ConfirmDialog } from "../components/ConfirmDialog";
import { SecretHostConfirm } from "../components/SecretHostConfirm";
import { installAuthFetch } from "../lib/authFetch";
import { HOSTS_CONFIRMED_HEADER } from "../lib/secretHostConfirm";
import { executeClientTool, type ClientToolContext } from "../mcp/clientTools";
import { runUiActions, type UiAction } from "../mcp/uiActions";

const REFUSED = {
  code: "secrets.other_host",
  params: { uses: [{ name: "PG", saved_for: ["db.example.com"], used_for: ["other.example"] }] },
};

vi.mock("../context/AuthContext", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../context/AuthContext")>()),
  useAuth: () => ({
    role: "admin",
    selectedRoles: ["admin"],
    capabilities: ["admin"],
    domainAccess: ["*"],
  }),
}));
vi.mock("../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/admin")>()),
  fetchSettings: vi.fn().mockResolvedValue({
    redirect: { enabled: false, threshold: 10000, default_format: "json", ttl: 3600 },
    sampling: { default_sample_size: 1000 },
    cache: { default_ttl: 300 },
    naming: { domain_prefix: false, convention: "none" },
  }),
  fetchSourceReach: vi.fn().mockResolvedValue(null),
}));
vi.mock("../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../hooks/useAdminQueries")>()),
  useSources: () => ({ sources: [], loading: false, refetch: vi.fn() }),
  useDomains: () => ({ domains: [], loading: false, refetch: vi.fn() }),
  useTables: () => ({ tables: [], loading: false, refetch: vi.fn() }),
}));

import { SourcesPage } from "../pages/SourcesPage";

const YES = "secret-host-confirm-yes";
const at = (testId: string) => ({ testId });

/** Every way a step can act on the button that answers the question. */
const ANSWERS: UiAction[] = [
  { do: "press", target: at(YES) },
  { do: "press", target: at(YES), changes: true },
  { do: "press", target: { role: "button", name: "Send it there" } },
  { do: "choose", target: at(YES), option: "x" },
  { do: "fill", target: at(YES), value: "x" },
  { do: "choose", target: at("secret-host-confirm"), option: "x" },
];

const context = () => ({ confirm: vi.fn(async () => true), paceMs: 0, waitMs: 150 });

let headers: (string | null)[];
let saves: string[];

beforeEach(() => {
  headers = [];
  saves = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (url, init) => {
    const asked = new Request(new URL(String(url), "http://localhost"), init as RequestInit);
    const json = (body: unknown, status = 200) =>
      new Response(JSON.stringify(body), {
        status,
        headers: { "Content-Type": "application/json" },
      });
    if (asked.url.includes("/admin/source-kinds/")) {
      return json({ cache_ttl_required: false, sentinel_path: true, tables_land: false });
    }
    if (asked.method !== "POST" || !asked.url.includes("dbt/register")) return json({});
    saves.push(asked.url);
    headers.push(asked.headers.get(HOSTS_CONFIRMED_HEADER));
    return json(REFUSED, 409);
  });
  installAuthFetch();
});
afterEach(() => vi.restoreAllMocks());

/** The question open on the real Sources page: a dbt Cloud source saved at another host. */
async function askedOnTheSourcesPage() {
  render(
    <>
      <SourcesPage />
      <SecretHostConfirm />
    </>,
  );
  await userEvent.click(await screen.findByTestId("sources-add-toggle"));
  await userEvent.click((await screen.findAllByTestId("source-type-option-dbt"))[0]);
  await userEvent.type(await screen.findByTestId("sources-id-input"), "shop-dbt");
  void fetch("/admin/dbt/register", { method: "POST", body: "{}" });
  await screen.findByTestId(YES);
}

describe("the question about another host, on the Sources page", () => {
  it.each(ANSWERS)("is not answered by %j", async (step) => {
    await askedOnTheSourcesPage();
    const ctx = context();
    const out = await runUiActions([step], ctx);
    expect(out.success).toBe(false);
    expect(out.steps.at(-1)).toContain("only the user answers");
    expect(ctx.confirm).not.toHaveBeenCalled();
    expect(headers).toEqual([null]);
    expect(screen.getByTestId(YES)).toBeInTheDocument();
  });

  it("is not dismissed by a step on the page behind it, nor by leaving the page", async () => {
    await askedOnTheSourcesPage();
    const behind = await runUiActions(
      [{ do: "fill", target: at("sources-id-input"), value: "y" }],
      context(),
    );
    expect(behind.success).toBe(false);
    const navigate = vi.fn();
    const left = await executeClientTool("navigate", { route: "/tables" }, {
      navigate,
    } as unknown as ClientToolContext);
    expect(left.success).toBe(false);
    expect(navigate).not.toHaveBeenCalled();
    expect(screen.getByTestId(YES)).toBeInTheDocument();
    expect(headers).toEqual([null]);
  });

  it("is answered by the user", async () => {
    await askedOnTheSourcesPage();
    fireEvent.click(screen.getByTestId(YES));
    await waitFor(() => expect(headers).toHaveLength(2));
    expect(headers[1]).not.toBeNull();
  });
});

describe("a save and its question in one go", () => {
  const Save = () => (
    <button
      data-testid="save"
      data-changes="true"
      onClick={() => void fetch("/admin/dbt/register", { method: "POST" })}
    >
      Save
    </button>
  );
  const steps = (how: "choose" | "press"): UiAction[] =>
    ["save", YES].map((id) =>
      how === "press"
        ? { do: "press", target: at(id) }
        : { do: "choose", target: at(id), option: "x" },
    );

  it("choose presses no button at all", async () => {
    render(
      <>
        <Save />
        <SecretHostConfirm />
      </>,
    );
    for (const step of steps("choose")) await runUiActions([step], context());
    expect(saves).toEqual([]);
  });

  it.each(["one list", "two calls"])("press asks for the save and stops there, %s", async (how) => {
    render(
      <>
        <Save />
        <SecretHostConfirm />
      </>,
    );
    const ctx = context();
    const [save, answer] = steps("press");
    if (how === "one list") await runUiActions([save, answer], ctx);
    else {
      await runUiActions([save], ctx);
      await runUiActions([answer], ctx);
    }
    expect(ctx.confirm).toHaveBeenCalledTimes(1);
    expect(headers).toEqual([null]);
  });
});

describe("any other confirmation", () => {
  it.each([true, false])("the shared one is the user's, destructive: %s", async (destructive) => {
    const onConfirm = vi.fn();
    render(
      <ConfirmDialog
        title="Delete it?"
        consequence="It goes."
        onConfirm={onConfirm}
        destructive={destructive}
        testId="gone"
      >
        {(open) => <button onClick={open}>open</button>}
      </ConfirmDialog>,
    );
    fireEvent.click(screen.getByText("open"));
    const target = at("gone-confirm");
    await screen.findByTestId("gone-confirm");
    for (const step of [
      { do: "press", target } as const,
      { do: "choose", target, option: "x" } as const,
    ]) {
      expect((await runUiActions([step], context())).success).toBe(false);
    }
    expect(onConfirm).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId("gone-confirm"));
    await waitFor(() => expect(onConfirm).toHaveBeenCalledTimes(1));
  });

  it("a control of Polly's own panel is the user's", async () => {
    const onClick = vi.fn();
    render(
      <div data-polly="panel">
        <button data-testid="chat-yes" onClick={onClick}>
          Yes
        </button>
      </div>,
    );
    const out = await runUiActions([{ do: "press", target: at("chat-yes") }], context());
    expect(out.success).toBe(false);
    expect(onClick).not.toHaveBeenCalled();
  });
});
