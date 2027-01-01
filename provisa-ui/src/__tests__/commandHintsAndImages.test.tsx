// Copyright (c) 2026 Kenneth Stott
// Canary: 6f0f6a0d-6a0e-4cf4-8d52-b2c1f5d0a7e3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2478: the hints of a command as they are declared and read, where an image result comes
// from, and the used agents a role lacks.

import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import { render, screen, waitFor, within } from "../test-utils/render";
import type { CommandHints } from "../api/actions";
import type { AgentContract, AgentDefinition, AgentImageSource } from "../api/agents";
import { FormLayout } from "../components/form/FormLayout";
import { ReturnedImage } from "../components/ReturnedImage";
import { CommandHintFields } from "../pages/commands/CommandHints";
import { NO_HINTS, hintFields } from "../pages/commands/hints";
import { ImageSourceFields } from "../pages/agents/ImageSourceFields";
import { EMPTY_AGENT, lackedByRoles } from "../pages/agents/agentDraft";

const t = ((key: string) => key) as unknown as Parameters<typeof hintFields>[0];
const read = (of: Parameters<typeof hintFields>[1]) =>
  Object.fromEntries(hintFields(t, of).map((f) => [f.label, f.value]));

describe("the hints of a command", () => {
  it("one not declared reads as not declared, never as no", () => {
    expect(read({ hints: { idempotent: false, reversible: true } })).toEqual({
      "commandHints.deterministic": "commandHints.notDeclared",
      "commandHints.idempotent": "commandsPage.no",
      "commandHints.reversible": "commandsPage.yes",
      "commandHints.reachesOutside": "commandHints.notDeclared",
    });
  });

  it("what is known is its time and cost, or not known yet", () => {
    const never = { usesModel: false, usualSeconds: null, usualCostUsd: null };
    expect(read({ known: never })["commandHints.usualTime"]).toBe("commandHints.notKnown");
    const known = read({ known: { usesModel: true, usualSeconds: 12.34, usualCostUsd: 0.0421 } });
    expect(known["commandHints.usesModel"]).toBe("commandsPage.yes");
    expect(known["commandHints.usualTime"]).toContain("12.3");
    expect(known["commandHints.usualCost"]).toContain("0.0421");
  });

  it("each is declared yes or no, and taken back", async () => {
    const seen = vi.fn();
    function Form() {
      const [hints, setHints] = useState<CommandHints>(NO_HINTS);
      return (
        <FormLayout>
          <CommandHintFields
            hints={hints}
            onChange={(next) => {
              seen(next.idempotent);
              setHints(next);
            }}
          />
        </FormLayout>
      );
    }
    render(<Form />);
    const user = userEvent.setup();
    for (const choice of ["No", "Yes", "Not declared"]) {
      const input = screen.getByTestId("command-hint-idempotent");
      await user.click(input);
      // Each hint's listbox stays rendered, hidden: the option is read from this one's own.
      const listbox = await waitFor(() => {
        const el = document.getElementById(input.getAttribute("aria-controls") ?? "");
        if (el === null) throw new Error("the idempotent hint has no listbox");
        return el;
      });
      await user.click(within(listbox).getByRole("option", { name: choice, hidden: true }));
    }
    expect(seen.mock.calls.flat()).toEqual([false, true, null]);
  });

  it("an agent is not asked whether it is deterministic", () => {
    render(
      <FormLayout>
        <CommandHintFields agent hints={NO_HINTS} onChange={() => {}} />
      </FormLayout>,
    );
    expect(screen.queryByTestId("command-hint-deterministic")).toBeNull();
    expect(screen.getByTestId("command-hint-reversible")).toBeInTheDocument();
  });
});

describe("an image result", () => {
  const contract: AgentContract = {
    ask: [],
    results: [
      { name: "margins", type: "rows", description: "" },
      { name: "summary", type: "text", description: "" },
    ],
  };

  it("is a chart of a result of rows, or comes from a command", async () => {
    let held: AgentImageSource = { command: "" };
    function Form() {
      const [source, setSource] = useState<AgentImageSource>(held);
      held = source;
      return (
        <FormLayout>
          <ImageSourceFields
            source={source}
            contract={contract}
            commands={["plot"]}
            onChange={setSource}
          />
        </FormLayout>
      );
    }
    render(<Form />);
    const user = userEvent.setup();
    await user.type(screen.getByTestId("agent-image-command"), "plot");
    expect(held).toEqual({ command: "plot" });
    await user.click(screen.getByTestId("agent-image-from"));
    await user.click(
      await screen.findByRole("option", { name: "A chart of a result", hidden: true }),
    );
    await user.type(screen.getByTestId("agent-image-category"), "region");
    await user.type(screen.getByTestId("agent-image-measure"), "margin");
    expect(held).toEqual({ chart: { result: "margins", category: "region", measure: "margin" } });
  });

  it("is shown with its caption", () => {
    render(
      <ReturnedImage image={{ media_type: "image/png", content: "aGk=", caption: "Margin" }} />,
    );
    expect(screen.getByRole("img", { name: "Margin" })).toHaveAttribute(
      "src",
      "data:image/png;base64,aGk=",
    );
  });
});

describe("the agents a role lacks", () => {
  const agent = (name: string, roles: string[], commands: string[] = []): AgentDefinition => ({
    ...EMPTY_AGENT,
    name,
    roles,
    commands,
  });

  it("are the used ones it is not entitled to, by itself or by a role it inherits from", () => {
    const desk = agent("desk", ["lead", "clerk", "guest"], ["pricing", "risk", "a_function"]);
    const others = [agent("pricing", ["staff"]), agent("risk", ["lead"]), agent("unused", [])];
    const roles = [
      { id: "staff" },
      { id: "lead", parents: ["staff"] },
      { id: "clerk", parents: ["staff"] },
      { id: "guest" },
    ];
    expect(lackedByRoles(desk, [desk, ...others], roles)).toEqual([
      { role: "clerk", agents: ["risk"] },
      { role: "guest", agents: ["pricing", "risk"] },
    ]);
  });
});
