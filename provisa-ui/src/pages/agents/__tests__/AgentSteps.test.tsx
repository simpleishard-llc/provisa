// Copyright (c) 2026 Kenneth Stott
// Canary: d2712115-33d6-4b4f-b255-7314fd7f5029
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2479: an agent's steps are added, moved, removed and edited on its Steps tab.

import { useEffect, useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "../../../test-utils/render";
import type { ActionArg } from "../../../api/actions";
import type { AgentDefinition, AgentStep } from "../../../api/agents";
import { FormLayout, FormRead } from "../../../components/form/FormLayout";
import { EMPTY_AGENT, asSaved } from "../agentDraft";
import { agentArguments, parametersOf, renamed } from "../stepDraft";
import { StepsFields } from "../StepsFields";

vi.mock("../../../hooks/useTableQueries", async (original) => ({
  ...(await original<typeof import("../../../hooks/useTableQueries")>()),
  useTables: () => ({ tables: [{ sqlSchema: "pet_store", sqlName: "pets", columns: [] }] }),
}));
vi.mock("../../../context/AuthContext", () => ({ useAuth: () => ({ capabilities: [] }) }));
vi.mock("../../../api/agents", async (original) => ({
  ...(await original<typeof import("../../../api/agents")>()),
  fetchModelProviders: vi.fn(async () => []),
}));
// The SQL editor as a plain field: what is typed in it is its own test's.
vi.mock("../../../components/CodeEditorField", () => ({
  CodeEditorField: (p: {
    label: string;
    value: string;
    onChange: (v: string) => void;
    tables?: { sqlSchema: string; sqlName: string }[];
    "data-testid": string;
  }) => (
    <textarea
      data-tables={p.tables?.map((x) => `${x.sqlSchema}.${x.sqlName}`).join(" ")}
      aria-label={p.label}
      value={p.value}
      onChange={(e) => p.onChange(e.currentTarget.value)}
      data-testid={p["data-testid"]}
    />
  ),
}));

const AGENT: AgentDefinition = {
  ...EMPTY_AGENT,
  name: "desk",
  commands: ["of_churn", "ping"],
  contract: {
    ask: [{ name: "region", type: "text", default: null, options: [], required: true }],
    results: [
      { name: "drivers", type: "rows", description: "" },
      { name: "summary", type: "text", description: "" },
    ],
  },
  settings: [{ name: "depth", type: "number", default: 5, options: [], setter: "person" }],
};
const TAKES: Record<string, ActionArg[]> = {
  of_churn: [
    { name: "above", type: "numeric" },
    { name: "unit", type: "text", default: "%" },
  ],
  ping: [],
};
const SALES: AgentStep = {
  name: "sales",
  does: "query",
  sql: "SELECT total FROM sales WHERE region = $1",
  params: [{ ask: "region" }],
  gives: null,
};
const CHURN: AgentStep = {
  name: "churn",
  does: "command",
  command: "of_churn",
  arguments: { above: { step: "sales", column: "total" } },
  gives: "drivers",
};
const SUMMARY: AgentStep = { name: "summary", does: "text", text: "Done.", gives: "summary" };

let plan: AgentStep[];
function Form({ start }: { start: AgentStep[] }) {
  const [agent, setAgent] = useState({ ...AGENT, plan: start });
  useEffect(() => {
    plan = asSaved(agent).plan;
  });
  return (
    <FormLayout>
      <StepsFields
        agent={agent}
        takes={TAKES}
        onChange={(change) => setAgent((was) => ({ ...was, ...change }))}
      />
    </FormLayout>
  );
}
const edit = (...start: AgentStep[]) => render(<Form start={start} />);
const type = (id: string, value: string) =>
  fireEvent.change(screen.getByTestId(id), { target: { value } });
const press = (name: string) => fireEvent.click(screen.getByRole("button", { name }));
const add = async (kind: string) => {
  fireEvent.click(screen.getByTestId("agent-add-step"));
  fireEvent.click(await screen.findByTestId(`agent-add-step-${kind}`));
};
/** The options of one dropdown, opened: every other one on the form has a list of its own. */
const optionsOf = async (id: string) => {
  const field = screen.getByTestId(id);
  if (!field.hasAttribute("aria-controls")) fireEvent.click(field);
  const list = await waitFor(() => {
    const found = document.getElementById(field.getAttribute("aria-controls") ?? "");
    expect(found).not.toBeNull();
    return found!;
  });
  return within(list).getAllByRole("option", { hidden: true });
};
const offered = async (id: string) => (await optionsOf(id)).map((o) => o.textContent);
const pick = async (id: string, name: string) => {
  const [option] = (await optionsOf(id)).filter((o) => o.textContent === name);
  fireEvent.click(option);
};

describe("the steps of an agent being edited", () => {
  it("adds a step of the kind chosen, under a name of its own", async () => {
    edit(SALES);
    await add("query");
    await add("query");
    await add("command");
    await add("text");
    await add("model");
    expect(plan.map((s) => [s.name, s.does])).toEqual([
      ["sales", "query"],
      ["query", "query"],
      ["query_2", "query"],
      ["command", "command"],
      ["text", "text"],
      ["model", "model"],
    ]);
    // A text gives the text result no step gives yet.
    expect(plan[4]).toMatchObject({ gives: "summary" });
  });

  it("moves a step and removes one, and changes nothing else", () => {
    edit(SALES, CHURN, SUMMARY);
    expect(screen.getByRole("button", { name: "Move sales up" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Move summary down" })).toBeDisabled();
    press("Move churn up");
    expect(plan).toEqual([CHURN, SALES, SUMMARY]);
    // What it names is after it now: still shown, and refused by the server's check on save.
    expect(screen.getByTestId("agent-step-0-argument-above")).toHaveValue("sales");
    press("Remove sales");
    expect(plan).toEqual([CHURN, SUMMARY]);
  });

  it("shows each step's own number after a move, and the first row of a step picked anew", async () => {
    const PRICES: AgentStep = { ...SALES, name: "prices" };
    edit({ ...SALES, limit: 5 }, { ...PRICES, limit: 10 }, CHURN);
    type("agent-step-0-limit-value", "7");
    press("Move sales down");
    expect(plan.map((s) => "limit" in s && s.limit)).toEqual([10, 7, false]);
    expect(screen.getByTestId("agent-step-0-limit-value")).toHaveValue("10");
    expect(screen.getByTestId("agent-step-1-limit-value")).toHaveValue("7");
    type("agent-step-2-argument-above-row", "3");
    await pick("agent-step-2-argument-above", "prices");
    expect(screen.getByTestId("agent-step-2-argument-above-row")).toHaveValue("1");
  });

  it("names a step again where later steps take a value from it", () => {
    edit(SALES, CHURN);
    const name = screen.getByTestId("agent-step-0-name");
    fireEvent.focus(name);
    // On the way it is empty, then another step's name: neither moves what names the other.
    for (const value of ["", "churn", "orders"]) type("agent-step-0-name", value);
    expect(plan[0].name).toBe("orders");
    expect(plan[1]).toEqual({
      ...CHURN,
      arguments: { above: { step: "orders", column: "total" } },
    });
  });

  it("gives a statement one value for each $N it takes, typed in or picked", async () => {
    edit({ ...SALES, sql: "", params: [] });
    // The editor is given the tables its suggestions come from.
    expect(screen.getByTestId("agent-step-0-sql")).toHaveAttribute("data-tables", "pet_store.pets");
    type("agent-step-0-sql", "SELECT '$9' FROM s WHERE a = $1 AND b = $2");
    expect(screen.queryByTestId("agent-step-0-param-9")).toBeNull();
    await pick("agent-step-0-param-1", "region");
    await pick("agent-step-0-param-2", "Text");
    type("agent-step-0-param-2-value", "north");
    await pick("agent-step-0-limit", "depth");
    await pick("agent-step-0-offset", "Number");
    type("agent-step-0-offset-value", "20");
    await pick("agent-step-0-gives", "drivers");
    expect(plan[0]).toEqual({
      name: "sales",
      does: "query",
      sql: "SELECT '$9' FROM s WHERE a = $1 AND b = $2",
      params: [{ ask: "region" }, "north"],
      limit: { setting: "depth" },
      offset: 20,
      gives: "drivers",
    });
    // A value the statement no longer takes is not saved.
    type("agent-step-0-sql", "SELECT 1 WHERE a = $1");
    expect(plan[0]).toMatchObject({ params: [{ ask: "region" }] });
  });

  it("offers only the steps before a step, and none that returns no rows", async () => {
    edit(SUMMARY, SALES, { ...CHURN, arguments: {} }, { ...SALES, name: "after" });
    expect(await offered("agent-step-2-argument-above")).toEqual([
      "Text",
      "Number",
      "Yes or no",
      "Your question",
      "region",
      "depth",
      "sales",
    ]);
  });

  it("gives a command the agent uses its arguments", async () => {
    edit(SALES, { ...CHURN, command: "", arguments: {} });
    expect(await offered("agent-step-1-command")).toEqual(["of_churn", "ping"]);
    await pick("agent-step-1-command", "of_churn");
    await pick("agent-step-1-argument-above", "sales");
    type("agent-step-1-argument-above-column", "total");
    type("agent-step-1-argument-above-row", "2");
    expect(plan[1]).toEqual({
      ...CHURN,
      arguments: { above: { step: "sales", column: "total", row: 1 } },
    });
    // Another command takes other arguments.
    await pick("agent-step-1-command", "ping");
    expect(plan[1]).toMatchObject({ command: "ping", arguments: {} });
  });

  it("writes a text, which gives a text result alone", async () => {
    edit({ ...SUMMARY, text: "" });
    type("agent-step-0-text", "In ${region}: {{drivers.0.total}}.");
    expect(plan[0]).toMatchObject({ text: "In ${region}: {{drivers.0.total}}." });
    expect(await offered("agent-step-0-gives")).toEqual(["summary"]);
  });

  it("changes no step where the agent is read", () => {
    render(
      <FormRead>
        <StepsFields agent={{ ...AGENT, plan: [SALES, CHURN] }} takes={TAKES} onChange={vi.fn()} />
      </FormRead>,
    );
    expect(screen.getByTestId("agent-step-1")).toHaveTextContent("Step 2: churn");
    expect(screen.queryAllByRole("button")).toEqual([]);
    expect(screen.queryByRole("textbox")).toBeNull();
  });
});

describe("a plan's draft", () => {
  it("leaves what names a step with the other one of that name", () => {
    const twin: AgentStep = { ...SALES };
    expect(renamed([SALES, twin, CHURN], 1, "returns")).toEqual([
      SALES,
      { ...twin, name: "returns" },
      CHURN,
    ]);
  });

  it("reads the parameters of a statement and not those in its texts and comments", () => {
    expect(parametersOf("SELECT $2::int, 'a $3', $1 -- $4\n/* $5 */ , $2")).toEqual([1, 2]);
  });

  it("knows what an agent takes as a command", () => {
    expect(agentArguments(AGENT)).toEqual([
      { name: "question", type: "text" },
      { name: "region", type: "text" },
      { name: "depth", type: "number", default: null },
      { name: "result", type: "text", default: "drivers" },
    ]);
  });
});
