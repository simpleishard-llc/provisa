// Copyright (c) 2026 Kenneth Stott
// Canary: 8d1f4a62-3c7e-4b95-a0e8-5f2c9d71b6e3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2471 review 4 (R1-ter): an agent's own setting saves itself, a switch as it is pressed and a
// typed value when its field is left, and both sit where Polly took them for a form's fields. She
// asks before she presses the switch, and before she fills a field that saves when it is left.
// The question takes the focus, as the conversation's buttons do, so a field must not save then.

import { useCallback, useRef, useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { TextInput } from "@mantine/core";
import { render, screen } from "../test-utils/render";
import { runUiActions, type UiAction } from "../mcp/uiActions";
import { AgentBlocks, type AgentBlocksOf } from "../pages/agents/AgentBlocks";
import type { AgentSetting } from "../api/agents";

function blocksOf(settings: AgentSetting[], onSetting: AgentBlocksOf["onSetting"]): AgentBlocksOf {
  return {
    offer: { name: "stock_desk" },
    page: { settings, page: "own", views: [], layout: [] },
    ask: [],
    version: null,
    made: null,
    changed: new Set<string>(),
    onSeen: () => {},
    held: false,
    onAsk: () => {},
    onSetting,
    domains: null,
    onDomains: () => {},
    conversation: () => null,
  } as unknown as AgentBlocksOf;
}

const setting = (name: string, over: Record<string, unknown>): AgentSetting =>
  ({
    name,
    type: "text",
    default: "",
    options: [],
    setter: "person",
    value: "",
    ...over,
  }) as AgentSetting;

const block = (name: string) =>
  ({ widget: "setting", width: "full", parameters: { setting: name } }) as never;

/** The person's answer, given after the question has taken the focus, as a press on the
 * conversation's own buttons does. */
function answering(yes: boolean) {
  return vi.fn(async () => {
    const elsewhere = document.createElement("button");
    document.body.appendChild(elsewhere);
    elsewhere.focus();
    await new Promise((r) => setTimeout(r, 0));
    elsewhere.remove();
    return yes;
  });
}

const run = (actions: UiAction[], confirm: ReturnType<typeof answering>) =>
  runUiActions(actions, { confirm, paceMs: 0, waitMs: 0 });

describe("an agent's own setting", () => {
  it("a switch, which saves as it is pressed, asks first; a no saves nothing", async () => {
    const onSetting = vi.fn();
    render(
      <AgentBlocks
        blocks={[block("notify_desk")]}
        of={blocksOf([setting("notify_desk", { type: "boolean", value: false })], onSetting)}
      />,
    );
    const confirm = answering(false);
    const out = await run(
      [{ do: "press", target: { testId: "agent-value-notify_desk" } }],
      confirm,
    );
    expect(confirm).toHaveBeenCalledTimes(1);
    expect(out.success).toBe(false);
    expect(onSetting).not.toHaveBeenCalled();
  });

  it("a switch, on a yes, saves", async () => {
    const onSetting = vi.fn();
    render(
      <AgentBlocks
        blocks={[block("notify_desk")]}
        of={blocksOf([setting("notify_desk", { type: "boolean", value: false })], onSetting)}
      />,
    );
    const out = await run(
      [{ do: "press", target: { testId: "agent-value-notify_desk" } }],
      answering(true),
    );
    expect(out.success).toBe(true);
    expect(onSetting).toHaveBeenCalledWith("notify_desk", true);
  });

  const typed = (onSetting: AgentBlocksOf["onSetting"]) =>
    render(
      <AgentBlocks
        blocks={[block("desk"), block("other")]}
        of={blocksOf([setting("desk", { value: "fx" }), setting("other", {})], onSetting)}
      />,
    );
  const fillAndLeave: UiAction[] = [
    { do: "press", target: { testId: "agent-value-desk" } },
    { do: "fill", target: { testId: "agent-value-desk" }, value: "rates" },
    { do: "press", target: { testId: "agent-value-other" } },
  ];

  it("a typed value, which saves when its field is left, asks before it is filled; a no saves nothing", async () => {
    const onSetting = vi.fn();
    typed(onSetting);
    const confirm = answering(false);
    const out = await run(fillAndLeave, confirm);
    // Asked at the fill, the second step: pressing a field only places the cursor.
    expect(confirm).toHaveBeenCalledTimes(1);
    expect(confirm.mock.calls[0]).toEqual([
      'Fill "Desk" with "rates"? It is saved when the field is left.',
    ]);
    expect(out.steps).toEqual([
      'Pressed the element with test id "agent-value-desk".',
      'The user declined: the element with test id "agent-value-desk" was not filled.',
    ]);
    expect(onSetting).not.toHaveBeenCalled();
    expect((screen.getByTestId("agent-value-desk") as HTMLInputElement).value).toBe("fx");
  });

  it("a typed value, on a yes, is saved once, when its field is left", async () => {
    const onSetting = vi.fn();
    typed(onSetting);
    const out = await run(fillAndLeave, answering(true));
    expect(out.success).toBe(true);
    expect(onSetting.mock.calls).toEqual([["desk", "rates"]]);
  });
});

/** A rename that saves, and closes, when its field is left: the favorite rename's own shape. */
function Rename({ onRename }: { onRename: (label: string) => void }) {
  const [editing, setEditing] = useState(true);
  const [label, setLabel] = useState("old");
  const field = useRef<HTMLInputElement>(null);
  const commit = useCallback(() => {
    onRename(label);
    setEditing(false);
  }, [label, onRename]);
  return (
    <>
      {editing ? (
        <TextInput
          ref={field}
          aria-label="Name"
          data-testid="rename"
          data-changes="true"
          value={label}
          onChange={(e) => setLabel(e.currentTarget.value)}
          onBlur={commit}
          autoFocus
        />
      ) : (
        <span data-testid="renamed">{label}</span>
      )}
      <button data-testid="elsewhere" data-changes="false">
        Elsewhere
      </button>
    </>
  );
}

describe("a field that saves and closes when it is left", () => {
  it("stays open, unsaved, while she asks; on a yes is filled and saved when left", async () => {
    const onRename = vi.fn();
    render(<Rename onRename={onRename} />);
    const out = await run(
      [
        { do: "fill", target: { testId: "rename" }, value: "new" },
        { do: "press", target: { testId: "elsewhere" } },
      ],
      answering(true),
    );
    expect(out.success).toBe(true);
    expect(onRename.mock.calls).toEqual([["new"]]);
    expect(screen.getByTestId("renamed").textContent).toBe("new");
  });

  it("on a no saves nothing", async () => {
    const onRename = vi.fn();
    render(<Rename onRename={onRename} />);
    const out = await run(
      [{ do: "fill", target: { testId: "rename" }, value: "new" }],
      answering(false),
    );
    expect(out.success).toBe(false);
    expect(onRename).not.toHaveBeenCalled();
  });
});
