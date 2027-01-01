// Copyright (c) 2026 Kenneth Stott
// Canary: c665e9d6-4fcf-43b4-9db7-a4e2d9bd0e43
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2471 review 3: a choice, and a press on a switch or a check box, may save itself. Outside a
// form Polly asks first unless the control says it changes nothing; inside one, whose Save asks,
// only a control that says it saves itself asks.

import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { Checkbox, Switch } from "@mantine/core";
import { Select } from "../components/Select";
import { render } from "../test-utils/render";
import { runUiActions, type UiAction } from "../mcp/uiActions";

const choose: UiAction = { do: "choose", target: { testId: "kind" }, option: "Daily" };
const pace = (answer: boolean) => ({ confirm: vi.fn(async () => answer), paceMs: 0, waitMs: 500 });

function Picker({ changes, onChange }: { changes?: "true" | "false"; onChange: () => void }) {
  const [value, setValue] = useState<string | null>(null);
  return (
    <Select
      label="Kind"
      data={["Daily", "Weekly"]}
      value={value}
      onChange={(v) => {
        setValue(v);
        onChange();
      }}
      data-testid="kind"
      {...(changes ? { "data-changes": changes } : {})}
    />
  );
}

describe("a choice", () => {
  it("outside a form asks first, and a no chooses nothing", async () => {
    const onChange = vi.fn();
    render(<Picker onChange={onChange} />);
    const ctx = pace(false);
    const out = await runUiActions([choose], ctx);
    expect(ctx.confirm).toHaveBeenCalledTimes(1);
    expect(out.success).toBe(false);
    expect(onChange).not.toHaveBeenCalled();
  });

  it("outside a form, on a yes, chooses", async () => {
    const onChange = vi.fn();
    render(<Picker onChange={onChange} />);
    const out = await runUiActions([choose], pace(true));
    expect(out.success).toBe(true);
    expect(onChange).toHaveBeenCalledTimes(1);
  });

  it("on a control that says it changes nothing does not ask", async () => {
    const onChange = vi.fn();
    render(<Picker changes="false" onChange={onChange} />);
    const ctx = pace(false);
    expect((await runUiActions([choose], ctx)).success).toBe(true);
    expect(ctx.confirm).not.toHaveBeenCalled();
  });

  it("in a form does not ask, unless the control says it saves itself", async () => {
    const onChange = vi.fn();
    const { unmount } = render(
      <div className="form-layout">
        <Picker onChange={onChange} />
      </div>,
    );
    const quiet = pace(false);
    expect((await runUiActions([choose], quiet)).success).toBe(true);
    expect(quiet.confirm).not.toHaveBeenCalled();
    unmount();
    render(
      <div className="form-layout">
        <Picker changes="true" onChange={onChange} />
      </div>,
    );
    const asked = pace(false);
    expect((await runUiActions([choose], asked)).success).toBe(false);
    expect(asked.confirm).toHaveBeenCalledTimes(1);
  });
});

describe("a press on a control it sets at once", () => {
  it("outside a form asks first, for a switch and a check box", async () => {
    for (const control of [
      <Switch key="s" label="On" onChange={vi.fn()} data-testid="set" />,
      <Checkbox key="c" label="On" onChange={vi.fn()} data-testid="set" />,
    ]) {
      const { unmount } = render(control);
      const ctx = pace(false);
      const out = await runUiActions([{ do: "press", target: { testId: "set" } }], ctx);
      expect(ctx.confirm).toHaveBeenCalledTimes(1);
      expect(out.success).toBe(false);
      unmount();
    }
  });

  it("in a form does not ask", async () => {
    render(
      <div className="form-layout">
        <Checkbox label="On" onChange={vi.fn()} data-testid="set" />
      </div>,
    );
    const ctx = pace(false);
    expect((await runUiActions([{ do: "press", target: { testId: "set" } }], ctx)).success).toBe(
      true,
    );
    expect(ctx.confirm).not.toHaveBeenCalled();
  });
});
