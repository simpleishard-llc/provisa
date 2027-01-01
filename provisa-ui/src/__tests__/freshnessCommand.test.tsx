// Copyright (c) 2026 Kenneth Stott
// Canary: 538383d2-1d71-4a99-acc5-3b85b709e496
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-858: a command that answers whether a table is fresh: the contract its author declares, the
// commands a table is offered, and a table whose command could not say.

import { useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import { render, screen, waitFor } from "../test-utils/render";

const fetchActions = vi.hoisted(() => vi.fn());
vi.mock("../api/actions", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/actions")>()),
  fetchActions,
}));

import type { FreshnessContract } from "../api/actions";
import { FormLayout } from "../components/form/FormLayout";
import { FreshnessContractFields } from "../pages/commands/FreshnessContractFields";
import { contractOf } from "../pages/commands/freshnessContract";
import { EMPTY_FORM } from "../pages/commands/types";
import { ProbeTypeFields } from "../pages/tables/ProbeTypeFields";
import type { RegisteredTable, Source } from "../types/admin";

const CONTRACT: FreshnessContract = { minInterval: 60, timeLimit: 10, role: "reader" };

beforeEach(() => {
  fetchActions.mockReset();
  fetchActions.mockResolvedValue({
    functions: [
      { name: "orders_version", freshnessContract: CONTRACT },
      { name: "plain", freshnessContract: null },
    ],
    webhooks: [{ name: "crm_version", freshnessContract: CONTRACT }],
  });
});

function ProbeForm({
  table,
  isView = false,
}: {
  table: Partial<RegisteredTable>;
  isView?: boolean;
}) {
  const [held, setHeld] = useState(table as RegisteredTable);
  return (
    <FormLayout>
      <ProbeTypeFields
        table={held}
        source={{ id: "s", type: "postgresql" } as Source}
        isView={isView}
        onChange={(change) => setHeld({ ...held, ...change })}
      />
      <output data-testid="held">{`${held.probeType}/${held.freshnessCommand}`}</output>
    </FormLayout>
  );
}

const offered = () => screen.queryAllByRole("option", { hidden: true }).map((o) => o.textContent);

describe("a table's freshness command", () => {
  it("is chosen among the commands that declare the contract", async () => {
    render(<ProbeForm table={{ probeType: null, freshnessCommand: null }} />);
    const user = userEvent.setup();
    await user.click(screen.getByTestId("table-probe-type"));
    await user.click(await screen.findByRole("option", { name: /^command/, hidden: true }));
    await user.click(screen.getByTestId("table-freshness-command"));
    await screen.findByRole("option", { name: "orders_version", hidden: true });
    expect(offered()).toContain("crm_version");
    expect(offered()).not.toContain("plain");
    await user.click(screen.getByRole("option", { name: "orders_version", hidden: true }));
    expect(screen.getByTestId("held")).toHaveTextContent("command/orders_version");
  });

  it("is dropped when the probe type is another", async () => {
    render(<ProbeForm table={{ probeType: "command", freshnessCommand: "orders_version" }} />);
    const user = userEvent.setup();
    await user.click(screen.getByTestId("table-probe-type"));
    await user.click(await screen.findByRole("option", { name: /^count/, hidden: true }));
    expect(screen.getByTestId("held")).toHaveTextContent("count/null");
  });

  it.each([
    ["a view", true, undefined],
    ["an org whose commands declare no contract", false, { functions: [], webhooks: [] }],
  ])("is not offered for %s", async (_case, isView, actions) => {
    if (actions) fetchActions.mockResolvedValue(actions);
    render(<ProbeForm isView={isView} table={{ probeType: null, freshnessCommand: null }} />);
    await waitFor(() => expect(fetchActions).toHaveBeenCalled());
    await userEvent.setup().click(screen.getByTestId("table-probe-type"));
    await screen.findByRole("option", { name: /^count/, hidden: true });
    expect(screen.queryByRole("option", { name: /^command/, hidden: true })).toBeNull();
  });

  it("that could not say shows freshness as unknown, with its error", () => {
    render(
      <ProbeForm
        table={{
          probeType: "command",
          freshnessCommand: "orders_version",
          freshnessUnknown: "command 'orders_version' failed: the warehouse is down",
        }}
      />,
    );
    const notice = screen.getByTestId("table-freshness-unknown");
    expect(notice).toHaveTextContent("Freshness unknown");
    expect(notice).toHaveTextContent("the warehouse is down");
  });
});

describe("the freshness contract of a command", () => {
  it("is declared with its interval, limit and role, and taken back", async () => {
    let held: FreshnessContract | null = null;
    function Form() {
      const [contract, setContract] = useState<FreshnessContract | null>(null);
      return (
        <FormLayout>
          <FreshnessContractFields
            contract={contract}
            roles={["reader", "admin"]}
            onChange={(next) => {
              held = next;
              setContract(next);
            }}
          />
        </FormLayout>
      );
    }
    render(<Form />);
    const user = userEvent.setup();
    await user.click(screen.getByTestId("freshness-contract-declares"));
    const interval = screen.getByTestId("freshness-contract-minInterval");
    await user.clear(interval);
    await user.type(interval, "300");
    await user.click(screen.getByTestId("freshness-contract-role"));
    await user.click(await screen.findByRole("option", { name: "reader", hidden: true }));
    expect(held).toEqual({ minInterval: 300, timeLimit: 10, role: "reader" });
    await user.click(screen.getByTestId("freshness-contract-declares"));
    expect(held).toBeNull();
  });

  it("is saved only for a command that reads", () => {
    const form = { ...EMPTY_FORM, freshnessContract: CONTRACT };
    expect(contractOf({ ...form, kind: "query" })).toEqual(CONTRACT);
    expect(contractOf({ ...form, kind: "mutation", implKind: "python" })).toBeNull();
  });
});
