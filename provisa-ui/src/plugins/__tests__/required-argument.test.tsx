// Copyright (c) 2026 Kenneth Stott
// Canary: 2d7a9c35-1e84-4b6f-9f03-c5a8e61b7d42
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1986: a required argument stays given. On the default demo the shelter's employee field
// requires `_id`; unchecking it built `employee(limit: 10) { ... }`, a query the schema refuses
// ("... but it was not provided."). The explorer never builds a query its schema refuses.
import React from "react";
import { describe, it, expect, vi } from "vitest";
import { render, fireEvent } from "@testing-library/react";
import { createRequire } from "module";
// @ts-expect-error -- CJS fork with no type declarations
import { Explorer } from "graphiql-explorer";

// The fork is CommonJS and requires graphql as CommonJS: its schema must come from the same copy.
const { buildSchema, parse, validate } = createRequire(import.meta.url)(
  "graphql",
) as typeof import("graphql");

const schema = buildSchema(`
  type Employee { id: Int firstName: String }
  type Query { employee(_id: Int!, limit: Int): [Employee!] }
`);

const QUERY = "query MyQuery {\n  employee(_id: 1, limit: 10) {\n    id\n  }\n}";

function renderExplorer(onEdit: (q: string) => void) {
  return render(
    React.createElement(Explorer, {
      schema,
      query: QUERY,
      onEdit,
      explorerIsOpen: true,
      title: "",
    }),
  );
}

function argToggle(container: HTMLElement, name: string): HTMLElement {
  const row = container.querySelector(`[data-arg-name="${name}"]`);
  expect(row).not.toBeNull();
  return row!.firstElementChild as HTMLElement;
}

describe("a required argument in the explorer (REQ-1986)", () => {
  it("cannot be unchecked, so the query keeps it", () => {
    const onEdit = vi.fn();
    const { container } = renderExplorer(onEdit);
    fireEvent.click(argToggle(container, "_id"));
    for (const [edited] of onEdit.mock.calls) {
      expect(validate(schema, parse(edited as string))).toEqual([]);
    }
    expect(onEdit.mock.calls.every(([q]) => (q as string).includes("_id: 1"))).toBe(true);
  });

  it("leaves an optional argument free to uncheck", () => {
    const onEdit = vi.fn();
    const { container } = renderExplorer(onEdit);
    fireEvent.click(argToggle(container, "limit"));
    expect(onEdit).toHaveBeenCalled();
    const edited = onEdit.mock.calls.at(-1)![0] as string;
    expect(edited).not.toContain("limit");
    expect(edited).toContain("_id: 1");
    expect(validate(schema, parse(edited))).toEqual([]);
  });
});
