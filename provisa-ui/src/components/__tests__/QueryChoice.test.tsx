// Copyright (c) 2027 Kenneth Stott
// Canary: 7af152f7-a496-4d34-a784-026d827dc02b
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-603: what an answer may use, chosen at a question box: API until it is changed, and any join
// only for a role the server offers it to.

import { afterEach, describe, expect, it, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import type { QueryChoice } from "../../api/queryChoices";
import { useQueryChoice } from "../../hooks/useQueryChoice";
import { render, screen, waitFor } from "../../test-utils/render";
import { QueryChoiceSelect } from "../QueryChoiceSelect";

const onError = vi.fn();

function Box({ role }: { role: string }) {
  const choice = useQueryChoice(role, onError);
  return <QueryChoiceSelect {...choice} size="xs" saves={false} testId="choice" />;
}

/** The server's choices of each role; a role not named is refused. */
function serves(choices: Record<string, QueryChoice[]>) {
  vi.spyOn(globalThis, "fetch").mockImplementation(async (_url, init) => {
    const role = new Headers(init?.headers).get("X-Provisa-Role") as string;
    return role in choices
      ? new Response(JSON.stringify({ choices: choices[role] }))
      : new Response("{}", { status: 403 });
  });
}

const offered = () =>
  screen.getAllByRole("option", { hidden: true }).map((option) => option.textContent);

afterEach(() => {
  vi.restoreAllMocks();
  onError.mockReset();
});

describe("what an answer may use", () => {
  it("is API until it is changed, and any join is offered where the server offers it", async () => {
    serves({ modeler: ["api", "sql_cypher", "any_join"], analyst: ["api", "sql_cypher"] });
    const { rerender } = render(<Box role="modeler" />);
    expect(screen.getByTestId("choice")).toHaveValue("API");
    await userEvent.click(screen.getByTestId("choice"));
    await waitFor(() =>
      expect(offered()).toEqual(["API", "SQL / Cypher", "SQL / Cypher, any join"]),
    );
    await userEvent.click(
      screen.getByRole("option", { name: "SQL / Cypher, any join", hidden: true }),
    );
    expect(screen.getByTestId("choice")).toHaveValue("SQL / Cypher, any join");
    // A role without it is asked with SQL / Cypher.
    rerender(<Box role="analyst" />);
    await waitFor(() => expect(screen.getByTestId("choice")).toHaveValue("SQL / Cypher"));
    expect(onError).not.toHaveBeenCalled();
  });

  it("says why the choices could not be read, and offers the two everyone has", async () => {
    serves({});
    render(<Box role="stranger" />);
    await waitFor(() => expect(onError).toHaveBeenCalledWith(expect.stringContaining("403")));
    await userEvent.click(screen.getByTestId("choice"));
    await waitFor(() => expect(offered()).toEqual(["API", "SQL / Cypher"]));
  });
});
