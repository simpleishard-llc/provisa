// Copyright (c) 2026 Kenneth Stott
// Canary: 27b25cf5-f580-4880-b811-d5981911a324
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2367: every dropdown shows at most DROPDOWN_LIMIT options, the first matches of what is
// typed, and says when more match than are shown, so typing narrows them.

import { describe, expect, it, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import { render, screen, within } from "../../test-utils/render";
import { Autocomplete, DataMultiSelect, DROPDOWN_LIMIT, Select, TagsInput } from "../Select";
import { MultiSelect } from "../MultiSelect";

const names = Array.from({ length: 5000 }, (_, i) => `opt-${String(i).padStart(4, "0")}`);

async function listed(): Promise<string[]> {
  const list = await screen.findByRole("listbox", { hidden: true });
  return within(list)
    .queryAllByRole("option", { hidden: true })
    .map((o) => o.textContent ?? "");
}

describe("a dropdown of 5,000 options", () => {
  it("shows the first 100 and says how many more match, and typing narrows them", async () => {
    render(<Select label="Pick" data={names} searchable />);
    const input = screen.getByRole("textbox", { name: "Pick" });
    await userEvent.click(input);
    const first = await listed();
    expect(DROPDOWN_LIMIT).toBe(100);
    expect(first).toHaveLength(DROPDOWN_LIMIT + 1);
    expect(first.slice(0, DROPDOWN_LIMIT)).toEqual(names.slice(0, DROPDOWN_LIMIT));
    expect(first[DROPDOWN_LIMIT]).toBe("4900 more options match. Type to narrow the list.");

    await userEvent.type(input, "opt-1");
    const narrowed = await listed();
    expect(narrowed.slice(0, 3)).toEqual(["opt-1000", "opt-1001", "opt-1002"]);
    expect(narrowed[DROPDOWN_LIMIT]).toBe("900 more options match. Type to narrow the list.");

    await userEvent.type(input, "23");
    expect(await listed()).toEqual(names.filter((n) => n.includes("opt-123")));
  });

  it("the more-match row cannot be picked", async () => {
    const onChange = vi.fn();
    render(<Select label="Pick" data={names} searchable onChange={onChange} />);
    await userEvent.click(screen.getByRole("textbox", { name: "Pick" }));
    await userEvent.click(
      await screen.findByText("4900 more options match. Type to narrow the list."),
    );
    expect(onChange).not.toHaveBeenCalled();
  });

  it("a caller's option renderer never sees the more-match row", async () => {
    const seen: string[] = [];
    render(
      <Select
        label="Pick"
        data={names}
        searchable
        renderOption={({ option }) => {
          seen.push(option.value);
          return option.label;
        }}
      />,
    );
    await userEvent.click(screen.getByRole("textbox", { name: "Pick" }));
    await screen.findByText("4900 more options match. Type to narrow the list.");
    expect(seen.every((v) => names.includes(v))).toBe(true);
  });

  it("a group cut short keeps its heading with what fits", async () => {
    const data = [
      { group: "A", items: names.slice(0, 60) },
      { group: "B", items: names.slice(60, 200) },
    ];
    render(<Select label="Pick" data={data} searchable />);
    await userEvent.click(screen.getByRole("textbox", { name: "Pick" }));
    const shown = await listed();
    expect(shown).toHaveLength(DROPDOWN_LIMIT + 1);
    expect(shown[DROPDOWN_LIMIT - 1]).toBe("opt-0099");
    expect(shown[DROPDOWN_LIMIT]).toBe("100 more options match. Type to narrow the list.");
  });

  it("the multi-select, autocomplete and tag input take the same limit", async () => {
    const { unmount } = render(
      <DataMultiSelect label="Many" data={names} searchable onChange={vi.fn()} />,
    );
    await userEvent.click(screen.getByRole("textbox", { name: "Many" }));
    expect(await listed()).toHaveLength(DROPDOWN_LIMIT + 1);
    unmount();

    const auto = render(<Autocomplete label="Auto" data={names} />);
    await userEvent.type(screen.getByRole("textbox", { name: "Auto" }), "opt");
    expect(await listed()).toHaveLength(DROPDOWN_LIMIT + 1);
    auto.unmount();

    const tags = render(<TagsInput label="Tags" data={names} />);
    await userEvent.type(screen.getByRole("textbox", { name: "Tags" }), "opt");
    expect(await listed()).toHaveLength(DROPDOWN_LIMIT + 1);
    tags.unmount();
  });

  it("the standard multi-select takes the same limit", async () => {
    render(
      <MultiSelect
        label="Tables"
        options={names.map((n) => ({ id: n, label: n }))}
        value={[]}
        onChange={vi.fn()}
      />,
    );
    await userEvent.click(screen.getByRole("combobox", { name: "Tables" }));
    const shown = await listed();
    expect(shown).toHaveLength(DROPDOWN_LIMIT + 1);
    expect(shown[DROPDOWN_LIMIT]).toBe("4900 more options match. Type to narrow the list.");
  });
});

describe("a dropdown fed more options than it shows", () => {
  // r520-512789-4: a relationship picker over 333 tables, rendered without `searchable`, showed the
  // first 100 and gave no way to reach the rest.
  it("a single select past the limit takes typing even without searchable", async () => {
    render(<Select label="Pick" data={names} searchable={false} />);
    const input = screen.getByRole("textbox", { name: "Pick" });
    expect(input).not.toHaveAttribute("readonly");
    await userEvent.click(input);
    await userEvent.type(input, "opt-123");
    expect(await listed()).toEqual(names.filter((n) => n.includes("opt-123")));
  });

  it("a multi-select past the limit takes typing even without searchable", async () => {
    render(<DataMultiSelect label="Many" data={names} onChange={vi.fn()} />);
    const input = screen.getByRole("textbox", { name: "Many" });
    expect(input).not.toHaveAttribute("readonly");
    await userEvent.click(input);
    await userEvent.type(input, "opt-123");
    expect(await listed()).toEqual(names.filter((n) => n.includes("opt-123")));
  });

  it("grouped options are counted across their groups", async () => {
    const data = [
      { group: "A", items: names.slice(0, 60) },
      { group: "B", items: names.slice(60, 120) },
    ];
    render(<Select label="Pick" data={data} />);
    expect(screen.getByRole("textbox", { name: "Pick" })).not.toHaveAttribute("readonly");
  });

  it("a short list keeps the caller's choice", () => {
    render(<Select label="Pick" data={names.slice(0, DROPDOWN_LIMIT)} />);
    expect(screen.getByRole("textbox", { name: "Pick" })).toHaveAttribute("readonly");
  });
});
