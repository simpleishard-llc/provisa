// Copyright (c) 2026 Kenneth Stott
// Canary: 3fd2105a-f149-49fa-ba07-dec64bcc060c
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A role's panel shows every value of the role under its form's labels, label beside value as
// every detail panel lays them out, an empty one as "—".

import { describe, it, expect, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "../../../test-utils/render";
import type { Role } from "../../../types/auth";
import { RoleRead } from "../RoleRead";

// REQ-1174: what each budget window has spent, as GET /admin/roles/{id}/llm-usage answers it.
const usage = vi.fn(async (_roleId: string) => ({
  windows: [
    {
      window: "hour" as const,
      unit: "tokens" as const,
      limit: 10000,
      used: 2500,
      frees_at: "2026-10-27T13:10:00+00:00",
    },
    { window: "month" as const, unit: "usd" as const, limit: 50, used: 0, frees_at: null },
  ],
}));
// REQ-2365: the role's effective rights, whose granted_by names the role of the chain each column's
// restriction names (null for an unrestricted column).
const access = { write: [], mask: null, row_rule: null, via: [], reach: "domain" as const };
const effective = vi.fn(async (roleId: string) => ({
  role: roleId,
  data: [
    {
      table_id: 7,
      domain: "sales",
      name: "sales.orders",
      table_name: "orders",
      reach: "domain" as const,
      columns: [
        { name: "id", scope: "domain", read: true, granted_by: null, ...access },
        { name: "margin", scope: "domain", read: true, granted_by: "analyst", ...access },
      ],
    },
  ],
}));
// REQ-2277 rule 6: names link to their pages for a viewer who opens them (EntityLink).
vi.mock("../../../context/AuthContext", () => ({
  useAuth: () => ({ capabilities: ["access_config", "table_registration"] }),
}));
vi.mock("../../../api/roleRights", () => ({
  fetchRoleLlmUsage: (roleId: string) => usage(roleId),
  fetchRoleEffective: (roleId: string) => effective(roleId),
}));

const steward: Role = {
  id: "data_steward",
  description: "What data_steward is for.",
  capabilities: ["data_residency", "masking_config"],
  effectiveCapabilities: ["data_residency", "masking_config"],
  demonstrated: ["create_relationship"],
  domain_access: ["*"],
  parents: ["analyst"],
  standard: false,
  residencyValues: ["eu", "no_region"],
  sessionVars: [
    { name: "tier", value: "gold" },
    { name: "desk", value: "7" },
  ],
  rateLimit: { requestsPerSecond: 20, maxQueryComplexity: 50, maxQueryTimeMs: 30000 },
  inactivityDays: 30, // REQ-2077
};

function fields(testId: string): [string, string][] {
  return within(screen.getByTestId(testId))
    .queryAllByRole("term")
    .map((dt) => [dt.textContent ?? "", dt.nextElementSibling?.textContent ?? ""]);
}

describe("a role's read view", () => {
  it("shows every value of the role, under the form's labels", () => {
    render(<RoleRead role={steward} />);
    expect(fields("role-read-fields")).toEqual([
      ["Role ID", "data_steward"],
      ["Description", "What data_steward is for."],
      ["Capabilities", "data_residency: eu, No region, masking_config"],
      ["Inherits from", "analyst"],
      ["Session values", "tier = golddesk = 7"],
      ["Tags", ""],
    ]);
    // REQ-1682: one name = value to a line.
    expect(
      Array.from(
        screen
          .getByTestId("role-session-values-data_steward")
          .querySelectorAll(".role-session-value"),
      ).map((line) => line.textContent),
    ).toEqual(["tier = gold", "desk = 7"]);
    expect(fields("role-read-limits")).toEqual([
      ["Requests / sec", "20"],
      ["Max query complexity", "50"],
      ["Max query time (ms)", "30000"],
      ["Remove grants unused for (days)", "30"],
    ]);
    // The grid every detail panel uses, not a bold label run into its value.
    expect(screen.getByTestId("role-read-fields")).toHaveClass("detail-fields");
    expect(screen.getByTestId("role-read-fields").querySelector("strong")).toBeNull();
  });

  it("says a standard role is Provisa's", () => {
    render(<RoleRead role={{ ...steward, standard: true }} />);
    expect(fields("role-read-fields")).toContainEqual([
      "Standard role",
      "Provisa's own, kept up to date by Provisa. Extend it with a role of your own that inherits from it.",
    ]);
  });

  it("shows an empty value as a dash, and a role with no domain as reaching no data", () => {
    render(
      <RoleRead
        role={{
          id: "guest",
          description: "What guest is for.",
          capabilities: [],
          effectiveCapabilities: [],
          demonstrated: [],
          domain_access: [],
          parents: [],
          standard: false,
          rateLimit: null,
        }}
      />,
    );
    expect(fields("role-read-fields")).toEqual([
      ["Role ID", "guest"],
      ["Description", "What guest is for."],
      ["Capabilities", "—"],
      ["Inherits from", "—"],
      ["Session values", "—"],
      ["Tags", ""],
    ]);
    const limits = fields("role-read-limits");
    for (const [, value] of limits.slice(0, -1)) expect(value).toBe("—");
    // REQ-2077: a role that removes no grant for going unused says so.
    expect(limits.at(-1)).toEqual(["Remove grants unused for (days)", "never"]);
  });
});

describe("a role's Reach (REQ-2365)", () => {
  it("shows its domains and the columns restricted to it or a role it inherits from together", async () => {
    render(<RoleRead role={steward} />);
    expect(effective).toHaveBeenCalledWith("data_steward");
    const list = await screen.findByTestId("role-restricted-data_steward");
    const rows = () => within(list).getAllByRole("listitem");
    // One row per table. An unrestricted column is not a restriction that names the role.
    expect(fields("role-read-reach").map(([label]) => label)).toEqual([
      "Domain Access",
      "Restricted columns (1)",
    ]);
    expect(rows().map((li) => li.textContent)).toEqual([
      "sales.orders1 columnrestricted to analyst",
    ]);
    fireEvent.click(screen.getByTestId("role-restricted-data_steward-toggle-7"));
    expect(rows()[1]).toHaveTextContent("margin, restricted to analyst");
    const links = within(rows()[1]).getAllByRole("link");
    expect(links.map((a) => a.getAttribute("href"))).toEqual([
      expect.stringMatching(/^\/tables.*7.*margin/),
      expect.stringMatching(/^\/security\/roles.*analyst/),
    ]);
  });

  it("keeps the total in the label, and the search box, while a search narrows the list", async () => {
    render(<RoleRead role={steward} />);
    await screen.findByTestId("role-restricted-data_steward");
    const box = screen.getByTestId("role-restricted-data_steward-search");
    fireEvent.change(box, { target: { value: "zebra" } });
    expect(screen.getByTestId("role-restricted-data_steward-none")).toBeInTheDocument();
    expect(screen.getByText("Restricted columns (1)")).toBeInTheDocument();
    expect(screen.getByTestId("role-restricted-data_steward-search")).toBe(box);
  });

  it("starts another role's list afresh", async () => {
    const { rerender } = render(<RoleRead role={steward} />);
    await screen.findByTestId("role-restricted-data_steward");
    fireEvent.change(screen.getByTestId("role-restricted-data_steward-search"), {
      target: { value: "margin" },
    });
    rerender(<RoleRead role={{ ...steward, id: "other" }} />);
    expect(screen.getByTestId("role-reach-loading-other")).toBeInTheDocument();
    expect(await screen.findByTestId("role-restricted-other-search")).toHaveValue("");
  });

  it("says a role no restriction names has no restricted columns, and one with no domain reaches no data", async () => {
    effective.mockResolvedValueOnce({ role: "guest", data: [] });
    render(<RoleRead role={{ ...steward, id: "guest", domain_access: [] }} />);
    await waitFor(() => expect(screen.queryByTestId("role-reach-loading-guest")).toBeNull());
    expect(fields("role-read-reach")).toEqual([
      ["Domain Access", "no domains: reaches no data"],
      ["Restricted columns", "—"],
    ]);
  });
});

describe("a role's LLM budget (REQ-1174)", () => {
  const budgeted: Role = {
    ...steward,
    rateLimit: {
      requestsPerSecond: null,
      maxQueryComplexity: null,
      maxQueryTimeMs: null,
      llmCallCap: { amount: 4000, unit: "tokens" },
      llmWindows: {
        hour: { amount: 10000, unit: "tokens" },
        day: null,
        week: null,
        month: { amount: 50, unit: "usd" },
      },
    },
  };

  it("shows each limit, what each window has spent and when room frees up", async () => {
    usage.mockClear();
    render(<RoleRead role={budgeted} />);
    expect(usage).toHaveBeenCalledWith("data_steward");
    await waitFor(() =>
      expect(screen.getByTestId("role-llm-hour-data_steward")).toHaveTextContent(
        "2,500 tokens of 10,000 tokens spent · room frees at",
      ),
    );
    const read = fields("role-read-llm-budget");
    expect(read[0]).toEqual(["Per call", "4,000 tokens"]);
    expect(read[2]).toEqual(["Per day", "—"]);
    expect(read[3]).toEqual(["Per week", "—"]);
    // Nothing spent: no time room frees up.
    expect(read[4]).toEqual(["Per 30 days", "$0.00 of $50.00 spent"]);
  });

  it("asks for no use of a role that sets no window", () => {
    usage.mockClear();
    render(<RoleRead role={steward} />);
    expect(usage).not.toHaveBeenCalled();
    for (const [, value] of fields("role-read-llm-budget")) expect(value).toBe("—");
  });
});
