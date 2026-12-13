// Copyright (c) 2026 Kenneth Stott
// Canary: d5fd736b-0167-4768-99b5-6f5a2f52eae3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-03, BULK ACCEPT and BULK ACCEPT UNDOES AS ONE): the dialog previews
// every mapping before any is made, accepts the checked ones together, and one press undoes them.

import { beforeEach, describe, expect, it, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import { render, screen, waitFor } from "../../../test-utils/render";

vi.mock("../../../context/AuthContext", () => ({
  useAuth: () => ({ capabilities: ["glossary_read", "glossary_rw"] }),
}));
const fetchMock = vi.fn();

import { BulkAcceptTermEdges } from "../BulkAcceptTermEdges";

const mapping = (from: number, refused: string | null, relationships: string[]) => ({
  from_term_id: from,
  from_name: `Term ${from}`,
  to_term_id: 9,
  to_name: "Customer",
  rel_type: "RELATED_TO",
  relationships,
  refused,
});
const PREVIEW = {
  mappings: [
    mapping(1, null, ["o-c", "o-c2"]),
    mapping(2, null, ["p-c"]),
    mapping(3, "Only its author may change it", ["q-c"]),
  ],
  without_suggestion: ["x-y"],
};
const SET = { id: 7, made_by: "ann", made_at: "2026-12-12T14:00:00+00:00", mappings: [{}, {}] };
const LISTED = ["o-c", "o-c2", "p-c", "q-c", "x-y"];

let latest: typeof SET | null;
let accept: Response | null;
const reply = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
const sent = (path: string) =>
  fetchMock.mock.calls
    .filter(([url, init]) => url === `/admin/glossary/edge-sets${path}` && init !== undefined)
    .map(([, init]) => JSON.parse((init as RequestInit).body as string));

beforeEach(() => {
  latest = null;
  accept = null;
  fetchMock.mockReset();
  fetchMock.mockImplementation(async (url: string) => {
    if (url.endsWith("/latest")) return reply({ change_set: latest });
    if (url.endsWith("/preview")) return reply(PREVIEW);
    if (url.endsWith("/undo")) {
      latest = null;
      return reply({ id: 7, restored: 2 });
    }
    if (accept === null) latest = SET;
    return accept ?? reply({ id: 7, accepted: 1 });
  });
  vi.stubGlobal("fetch", fetchMock);
});

describe("accepting suggested term edges together", () => {
  it("previews every mapping, makes none until accepted, and sends only the checked ones", async () => {
    const onChanged = vi.fn();
    render(<BulkAcceptTermEdges relationships={LISTED} onChanged={onChanged} />);
    await userEvent.click(await screen.findByTestId("health-bulk-accept-open"));
    const second = await screen.findByTestId("health-bulk-accept-choose-2-RELATED_TO-9");
    expect(sent("/preview")).toEqual([{ relationships: LISTED }]);
    expect(sent("")).toEqual([]);
    // One the viewer may not curate says why and cannot be chosen.
    expect(screen.getByTestId("health-bulk-accept-choose-3-RELATED_TO-9")).toBeDisabled();
    expect(screen.getByTestId("health-bulk-accept-refused-3-RELATED_TO-9")).toHaveTextContent(
      "Only its author may change it",
    );
    expect(screen.getByTestId("health-bulk-accept-without")).toHaveTextContent("1");
    const button = screen.getByTestId("health-bulk-accept-accept");
    expect(button).toHaveTextContent("2");
    await userEvent.click(second);
    expect(button).toHaveTextContent("1");
    await userEvent.click(button);
    await waitFor(() => expect(onChanged).toHaveBeenCalledOnce());
    // The dialog closes, and the accept just made is the one to undo.
    expect(await screen.findByTestId("health-bulk-accept-undo")).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByTestId("health-bulk-accept-accept")).toBeNull());
    expect(sent("")).toEqual([
      {
        relationships: ["o-c", "o-c2"],
        edges: [{ from_term_id: 1, to_term_id: 9, rel_type: "RELATED_TO" }],
      },
    ]);
  });

  it("says why an accept was refused", async () => {
    accept = reply({ detail: "English", code: "glossary.edge_set_changed", params: {} }, 409);
    const onChanged = vi.fn();
    render(<BulkAcceptTermEdges relationships={LISTED} onChanged={onChanged} />);
    await userEvent.click(await screen.findByTestId("health-bulk-accept-open"));
    await userEvent.click(await screen.findByTestId("health-bulk-accept-accept"));
    expect(await screen.findByTestId("health-bulk-accept-error")).toHaveTextContent(
      "changed since the preview",
    );
    expect(onChanged).not.toHaveBeenCalled();
  });

  it("undoes the latest accept in one press", async () => {
    latest = SET;
    const onChanged = vi.fn();
    render(<BulkAcceptTermEdges relationships={[]} onChanged={onChanged} />);
    expect(await screen.findByTestId("health-bulk-accept-latest")).toHaveTextContent("2");
    // Nothing uncovered is left to accept.
    expect(screen.queryByTestId("health-bulk-accept-open")).toBeNull();
    await userEvent.click(screen.getByTestId("health-bulk-accept-undo"));
    await waitFor(() => expect(onChanged).toHaveBeenCalledOnce());
    expect(sent("/7/undo")).toEqual([{}]);
    await waitFor(() => expect(screen.queryByTestId("health-bulk-accept-undo")).toBeNull());
  });
});
