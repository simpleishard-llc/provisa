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
    vi.fn(async () => new Response(JSON.stringify(body), { status })),
  );
}

describe("the Neo4j export dialog", () => {
  beforeEach(() => {
    vi.mocked(notifySuccess).mockClear();
    download.mockClear();
    render(
      <MantineProvider>
        <Neo4jExportModal nodes={[]} edges={[]} onClose={vi.fn()} />
      </MantineProvider>,
    );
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
});
