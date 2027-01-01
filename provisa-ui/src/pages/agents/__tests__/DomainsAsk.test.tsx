// Copyright (c) 2026 Kenneth Stott
// Canary: d744beff-fe45-48dd-bbe7-f6a7648a3552
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2471, REQ-2277: the domains list is drawn for the domains shown, those a question is asked
// within and an agent's own setting. Only the last saves what is pressed, so only there does Polly
// ask first, whatever drew the list.

import { Menu } from "@mantine/core";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { AgentValue } from "../../../api/agents";
import { NavBarDomainList } from "../../../components/NavBarDomainList";
import { runUiActions, type UiAction } from "../../../mcp/uiActions";
import { render, screen } from "../../../test-utils/render";
import type { AgentBlocksOf } from "../AgentBlocks";
import { DomainsBlock, SettingBlock } from "../AskBlocks";

const DOMAINS = ["sales", "support"];
const onSetting = vi.fn<(name: string, value: AgentValue) => void>();
const onDomains = vi.fn<(domains: string[]) => void>();
const of = {
  offer: { domains: DOMAINS },
  page: {
    settings: [
      {
        name: "domains",
        type: "domains",
        options: DOMAINS,
        default: DOMAINS,
        setter: "person",
        fixed: false,
        value: DOMAINS,
      },
    ],
  },
  held: false,
  domains: null,
  onSetting,
  onDomains,
} as unknown as AgentBlocksOf;
const block = (widget: string, parameters: Record<string, unknown>) => ({
  widget,
  width: "whole" as const,
  parameters,
});

/** Polly presses `testIds` in turn, the person answering `yes`; how often they were asked. */
async function pressed(testIds: string[], yes: boolean, changes?: boolean): Promise<number> {
  const confirm = vi.fn(async () => yes);
  await screen.findByTestId(testIds[0]);
  const steps: UiAction[] = testIds.map((testId) => ({ do: "press", target: { testId } }));
  if (changes) steps[steps.length - 1] = { ...steps[steps.length - 1], changes } as UiAction;
  await runUiActions(steps, { confirm, paceMs: 0, waitMs: 2000 });
  return confirm.mock.calls.length;
}

beforeEach(() => {
  onSetting.mockReset();
  onDomains.mockReset();
});

describe("the domains an agent's setting keeps", () => {
  const SETTING = ["agent-value-domains", "navbar-domain-item-support"];
  const draw = () =>
    render(<SettingBlock block={block("setting", { setting: "domains" })} of={of} inBox />);

  it.each([undefined, true])("asks first, and a no saves nothing (step says %s)", async (says) => {
    draw();
    expect(await pressed(SETTING, false, says)).toBe(1);
    expect(onSetting).not.toHaveBeenCalled();
  });

  it("saves them on a yes", async () => {
    draw();
    expect(await pressed(SETTING, true)).toBe(1);
    expect(onSetting).toHaveBeenCalledWith("domains", ["sales"]);
  });
});

describe("the domains nothing keeps for the agent", () => {
  it("asks nothing for those a question is asked within", async () => {
    render(<DomainsBlock block={block("domains", {})} of={of} inBox />);
    expect(await pressed(["agent-domains", "navbar-domain-item-support"], false)).toBe(0);
    expect(onDomains).toHaveBeenCalledWith(["sales"]);
  });

  it("asks nothing for those the navbar shows", async () => {
    const onToggle = vi.fn();
    render(
      <Menu opened withinPortal={false}>
        <Menu.Dropdown>
          <NavBarDomainList
            domains={DOMAINS}
            checkedDomains={new Set(DOMAINS)}
            onToggle={onToggle}
            saves={false}
          />
        </Menu.Dropdown>
      </Menu>,
    );
    expect(await pressed(["navbar-domain-item-support"], false)).toBe(0);
    expect(onToggle).toHaveBeenCalledWith("support");
  });
});
