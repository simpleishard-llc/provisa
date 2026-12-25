// Copyright (c) 2026 Kenneth Stott
// Canary: 4b9e1d72-8c35-4a60-b2f7-3e8d6c1a5f94
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A command's Bindings tab: its name in each language, its own name where none is declared, a
// language it is left out of said so; the form renames it or leaves it out, never out of SQL.

import { describe, it, expect, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "../../../test-utils/render";
import { CommandBindingsFields, CommandBindingsRead } from "../CommandBindings";
import type { LanguageBindings } from "../../../api/actions";

describe("CommandBindingsRead", () => {
  it("shows each language's name, its own where none is declared, and where it is left out", () => {
    render(
      <CommandBindingsRead
        name="meta_schema"
        bindings={{ cypher: { name: "apoc.meta.schema" }, graphql: { exclude: true } }}
      />,
    );
    expect(screen.getByTestId("command-binding-read-cypher")).toHaveTextContent("apoc.meta.schema");
    expect(screen.getByTestId("command-binding-read-sql")).toHaveTextContent("meta_schema");
    expect(screen.getByTestId("command-binding-read-graphql")).toHaveTextContent("Not offered");
  });
});

describe("CommandBindingsFields", () => {
  it("renames the command in a language", () => {
    const onChange = vi.fn();
    render(
      <CommandBindingsFields name="meta_schema" bindings={{}} returned={[]} onChange={onChange} />,
    );
    fireEvent.change(screen.getByTestId("command-binding-name-cypher"), {
      target: { value: "apoc.meta.schema" },
    });
    expect(onChange).toHaveBeenCalledWith({ cypher: { name: "apoc.meta.schema" } });
  });

  it("leaves the command out of a language, and back in", () => {
    const onChange = vi.fn();
    const { rerender } = render(
      <CommandBindingsFields name="meta_schema" bindings={{}} returned={[]} onChange={onChange} />,
    );
    fireEvent.click(screen.getByTestId("command-binding-exclude-graphql"));
    expect(onChange).toHaveBeenLastCalledWith({ graphql: { exclude: true } });
    rerender(
      <CommandBindingsFields
        name="meta_schema"
        bindings={{ graphql: { exclude: true } }}
        returned={[]}
        onChange={onChange}
      />,
    );
    expect(screen.getByTestId("command-binding-name-graphql")).toBeDisabled();
    fireEvent.click(screen.getByTestId("command-binding-exclude-graphql"));
    expect(onChange).toHaveBeenLastCalledWith({});
  });

  it("offers no way to leave the command out of SQL", () => {
    render(
      <CommandBindingsFields name="meta_schema" bindings={{}} returned={[]} onChange={vi.fn()} />,
    );
    expect(screen.queryByTestId("command-binding-exclude-sql")).toBeNull();
    expect(screen.getByText("Always offered")).toBeInTheDocument();
  });
});

describe("the template of the MCP binding (REQ-2466)", () => {
  const template = { name: "change_map.html", html: "<p>map</p>", columns: ["initiative"] };

  function fields(bindings: LanguageBindings, returned: string[] = []) {
    const onChange = vi.fn();
    render(
      <CommandBindingsFields
        name="change_map"
        bindings={bindings}
        returned={returned}
        onChange={onChange}
      />,
    );
    return onChange;
  }

  it("is read as its file and the columns it needs, and not at all without one", () => {
    const { rerender } = render(
      <CommandBindingsRead name="change_map" bindings={{ mcp: { template } }} />,
    );
    const read = screen.getByTestId("command-template-read");
    expect(read).toHaveTextContent("change_map.html");
    expect(read).toHaveTextContent("Needs: initiative");
    rerender(<CommandBindingsRead name="change_map" bindings={{}} />);
    expect(screen.queryByTestId("command-template-read")).toBeNull();
  });

  it("is the file chosen", async () => {
    const onChange = fields({});
    expect(screen.queryByTestId("command-template-columns")).toBeNull();
    const file = new File(["<p>map</p>"], "change_map.html", { type: "text/html" });
    fireEvent.change(document.querySelector('input[type="file"]')!, { target: { files: [file] } });
    await waitFor(() =>
      expect(onChange).toHaveBeenCalledWith({ mcp: { template: { ...template, columns: [] } } }),
    );
  });

  it("offers the command's columns as those it needs", async () => {
    const onChange = fields({ mcp: { template } }, ["initiative", "severity"]);
    fireEvent.click(screen.getByTestId("command-template-columns"));
    fireEvent.click(await screen.findByRole("option", { name: "severity", hidden: true }));
    expect(onChange).toHaveBeenLastCalledWith({
      mcp: { template: { ...template, columns: ["initiative", "severity"] } },
    });
  });

  it("stays when the command is renamed there, and goes when removed", () => {
    const onChange = fields({ mcp: { template } });
    fireEvent.change(screen.getByTestId("command-binding-name-mcp"), {
      target: { value: "map" },
    });
    expect(onChange).toHaveBeenLastCalledWith({ mcp: { name: "map", template } });
    fireEvent.click(screen.getByTestId("command-template-remove"));
    expect(onChange).toHaveBeenLastCalledWith({});
  });

  it("is not offered for a command left out of MCP", () => {
    fields({ mcp: { exclude: true } });
    expect(screen.queryByTestId("command-template-choose")).toBeNull();
  });
});
