// Copyright (c) 2026 Kenneth Stott
// Canary: 9a27c5e8-4d13-4b6f-a7f0-c3e81b5d2067
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-713, REQ-715: the script is the server's, and what Neo4j has no type for is said by name.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import "../../../i18n";
import { Neo4jExportModal } from "../Neo4jExportModal";
import { notifySuccess } from "../../../lib/notifySuccess";

const download = vi.hoisted(() => vi.fn());
vi.mock("../graph-export", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../graph-export")>()),
  downloadBlob: download,
}));
vi.mock("../../../lib/notifySuccess", () => ({ notifySuccess: vi.fn() }));

const KEPT = [
  { on: "Trade:Shops", property: "detail", reason: "a map" },
  { on: "SOLD", property: "steps", reason: "a list of lists" },
];
const SAID = "Kept as text, since Neo4j has no type for them: Trade:Shops.detail, SOLD.steps";

function answering(body: unknown, status = 200) {
  vi.stubGlobal(
    "fetch",
    vi.fn(
      async () =>
        new Response(JSON.stringify(body), {
          status,
          headers: { "content-type": "application/json" },
        }),
    ),
  );
}

/** What the last request sent: its address, its headers and its body. */
function sent() {
  const [url, init] = vi.mocked(fetch).mock.calls.at(-1) as [string, RequestInit];
  return { url, headers: init.headers, body: JSON.parse(init.body as string) };
}

const choose = (name: string) => fireEvent.click(screen.getByRole("radio", { name }));

const QUERIES = [
  { id: "f2", query: "MATCH (n) RETURN n" },
  { id: "f1", query: "MATCH (m) RETURN m" },
];

const dialog = (queries = QUERIES) =>
  render(
    <MantineProvider>
      <Neo4jExportModal
        nodes={[]}
        edges={[]}
        queries={queries}
        roleHeader="analyst"
        domains={new Set(["sales"])}
        onClose={vi.fn()}
      />
    </MantineProvider>,
  );

describe("the Neo4j export dialog", () => {
  let unmount: () => void;
  beforeEach(() => {
    vi.mocked(notifySuccess).mockClear();
    download.mockClear();
    ({ unmount } = dialog());
  });
  afterEach(() => vi.unstubAllGlobals());

  it("downloads the server's script and names what it keeps as text", async () => {
    answering({ script: "MERGE (n);", kept_as_text: KEPT });
    fireEvent.click(screen.getByTestId("neo4j-download-script-btn"));
    expect(await screen.findByTestId("neo4j-export-message")).toHaveTextContent(SAID);
    const [blob, name] = download.mock.calls[0] as [Blob, string];
    expect(name).toBe("graph.cypher");
    expect(blob.size).toBe("MERGE (n);".length);
  });

  it("says why a script could not be written, and downloads nothing", async () => {
    answering({ detail: "No schema for role 'x'" }, 503);
    fireEvent.click(screen.getByTestId("neo4j-download-script-btn"));
    expect(await screen.findByTestId("neo4j-export-message")).toHaveTextContent(
      "No schema for role 'x'",
    );
    expect(download).not.toHaveBeenCalled();
  });

  it("keeps an export that wrote something as text in place, with the count", async () => {
    answering({ imported: 3, errors: [], kept_as_text: KEPT });
    fireEvent.click(screen.getByTestId("neo4j-export-btn"));
    const said = await screen.findByTestId("neo4j-export-message");
    expect(said).toHaveTextContent(`3 statements imported. ${SAID}`);
    expect(notifySuccess).not.toHaveBeenCalled();
  });

  it("tells a clean export in a toast", async () => {
    answering({ imported: 3, errors: [], kept_as_text: [] });
    fireEvent.click(screen.getByTestId("neo4j-export-btn"));
    await waitFor(() => expect(notifySuccess).toHaveBeenCalledWith("3 statements imported."));
    expect(screen.queryByTestId("neo4j-export-message")).toBeNull();
  });

  // REQ-713, REQ-2176: a query's whole answer and the session are read by the server.
  it("exports what is drawn until another is chosen", async () => {
    answering({ script: "", kept_as_text: [] });
    fireEvent.click(screen.getByTestId("neo4j-download-script-btn"));
    await waitFor(() => expect(download).toHaveBeenCalled());
    expect(sent().body).toEqual({ nodes: [], edges: [] });
  });

  it("sends the query, and nothing of its answer, as the role and within the domains", async () => {
    answering({ imported: 3, errors: [], kept_as_text: [] });
    choose("This query");
    fireEvent.change(screen.getByTestId("neo4j-password-input"), { target: { value: "pw" } });
    fireEvent.click(screen.getByTestId("neo4j-export-btn"));
    await waitFor(() => expect(notifySuccess).toHaveBeenCalled());
    expect(sent()).toEqual({
      url: "/data/neo4j-export?domains=sales",
      headers: { "Content-Type": "application/json", "X-Provisa-Role": "analyst" },
      body: {
        read: "query",
        query: "MATCH (n) RETURN n",
        variables: {},
        url: "http://localhost:7474",
        username: "neo4j",
        password: "pw",
        database: "neo4j",
      },
    });
  });

  // REQ-352: a Cypher query's values are its variables, and a body with params is refused.
  it("sends a query's variables for its script too", async () => {
    answering({ script: "MERGE (n);", kept_as_text: [] });
    choose("This query");
    fireEvent.click(screen.getByTestId("neo4j-download-script-btn"));
    await waitFor(() => expect(download).toHaveBeenCalled());
    expect(sent().url).toBe("/data/neo4j-export/script?domains=sales");
    expect(sent().body).toEqual({ read: "query", query: "MATCH (n) RETURN n", variables: {} });
  });

  it("asks for the session's script by name alone", async () => {
    answering({ script: "MERGE (n);", kept_as_text: [] });
    choose("My session");
    fireEvent.click(screen.getByTestId("neo4j-download-script-btn"));
    await waitFor(() => expect(download).toHaveBeenCalled());
    expect(sent().body).toEqual({ read: "session" });
  });

  it("words a refusal by its code", async () => {
    answering({ detail: "raw", code: "cypher.export_over_limit", params: { limit: 7 } }, 413);
    choose("This query");
    fireEvent.click(screen.getByTestId("neo4j-export-btn"));
    expect(await screen.findByTestId("neo4j-export-message")).toHaveTextContent(
      "An export holds at most 7 nodes and relationships",
    );
  });

  it("offers no query where no frame answered one", () => {
    unmount();
    dialog([]);
    expect(screen.getByRole("radio", { name: "This query" })).toBeDisabled();
  });

  describe("in flight", () => {
    let signal: AbortSignal;
    beforeEach(() => {
      vi.stubGlobal(
        "fetch",
        vi.fn(
          (_url: string, init: RequestInit) =>
            new Promise((_, reject) => {
              signal = init.signal as AbortSignal;
              signal.addEventListener("abort", () => reject(signal.reason));
            }),
        ),
      );
    });

    it("is stopped by Cancel, which says so", async () => {
      choose("My session");
      fireEvent.click(screen.getByTestId("neo4j-export-btn"));
      fireEvent.click(await screen.findByTestId("neo4j-cancel-btn"));
      expect(signal.aborted).toBe(true);
      expect(await screen.findByTestId("neo4j-export-message")).toHaveTextContent(
        "Export cancelled. If Neo4j was already storing it, the data may have been stored there.",
      );
      expect(screen.queryByTestId("neo4j-cancel-btn")).toBeNull();
    });

    it("is stopped when the dialog closes", () => {
      choose("This query");
      fireEvent.click(screen.getByTestId("neo4j-export-btn"));
      expect(signal.aborted).toBe(false);
      unmount();
      expect(signal.aborted).toBe(true);
    });
  });
});
