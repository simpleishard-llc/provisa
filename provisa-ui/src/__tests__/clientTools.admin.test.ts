// Copyright (c) 2026 Kenneth Stott
// Canary: 73d0a708-e7d4-4d24-8c91-674c7034f2a3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2114: Polly's changes through the admin API, sent from the user's own session only after
// they confirm the change shown to them; a REST route the UI calls reached the same way.

import { RefusedChanges } from "../mcp/refusedChanges";
import { afterEach, describe, expect, it, vi } from "vitest";
import { executeClientTool, type ClientToolContext } from "../mcp/clientTools";

function context(confirmed: boolean, file: File | null = null): ClientToolContext {
  return {
    navigate: vi.fn(),
    confirm: vi.fn(async () => confirmed),
    runMutation: vi.fn(),
    presentChoice: vi.fn(),
    runAdminMutation: vi.fn(async () => ({ success: true, message: '{"createSource":{}}' })),
    chooseFile: vi.fn(async () => file),
    refusals: new RefusedChanges(),
    refusedBefore: String,
    changed: vi.fn(),
  };
}

describe("admin_mutation", () => {
  it("shows the mutation and its summary, then sends it once confirmed", async () => {
    const ctx = context(true);
    const mutation = 'mutation { createSource(input: {id: "x"}) { success } }';
    const result = await executeClientTool(
      "admin_mutation",
      { mutation, variables: { a: 1 }, summary: "Create the source x." },
      ctx,
    );
    expect(ctx.confirm).toHaveBeenCalledWith({
      title: "Make this change?",
      message: "Create the source x.",
      detail: `${mutation}\n\n{\n  "a": 1\n}`,
    });
    expect(ctx.runAdminMutation).toHaveBeenCalledWith(mutation, { a: 1 });
    expect(result.success).toBe(true);
  });

  it("sends nothing when the user cancels", async () => {
    const ctx = context(false);
    const result = await executeClientTool(
      "admin_mutation",
      { mutation: "mutation { x }", summary: "Do x." },
      ctx,
    );
    expect(ctx.runAdminMutation).not.toHaveBeenCalled();
    expect(result).toEqual({ success: false, message: "Cancelled by the user." });
  });
});

describe("admin_request", () => {
  afterEach(() => vi.restoreAllMocks());

  it("asks the person to send a request to the data stewards, and sends none without a yes (REQ-2467)", async () => {
    const sent = vi.spyOn(globalThis, "fetch");
    const ctx = context(false);
    const body = { text: "A team is missing", kind: "not_sure" };
    await executeClientTool(
      "admin_request",
      {
        method: "POST",
        path: "/admin/improvement-requests",
        body,
        summary: "Ask the data stewards of sales: A team is missing",
      },
      ctx,
    );
    expect(ctx.confirm).toHaveBeenCalledWith({
      title: "Send this request?",
      message: "Ask the data stewards of sales: A team is missing",
      detail: `POST /admin/improvement-requests\n${JSON.stringify(body, null, 2)}`,
    });
    expect(sent).not.toHaveBeenCalled();
  });

  it("runs a GET at once, from the user's session", async () => {
    const ctx = context(false);
    const fetchSpy = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValue(new Response('[{"id": 7}]', { status: 200, statusText: "OK" }));
    const result = await executeClientTool(
      "admin_request",
      { method: "GET", path: "/admin/discover/candidates", summary: "List candidates." },
      ctx,
    );
    expect(ctx.confirm).not.toHaveBeenCalled();
    expect(fetchSpy).toHaveBeenCalledWith("/admin/discover/candidates", { method: "GET" });
    // A read changes nothing: no screen reads again.
    expect(ctx.changed).not.toHaveBeenCalled();
    expect(result).toEqual({ success: true, message: '200 OK\n[{"id": 7}]' });
  });

  it("confirms a change and sends its JSON body", async () => {
    const ctx = context(true);
    const fetchSpy = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValue(new Response("{}", { status: 200, statusText: "OK" }));
    await executeClientTool(
      "admin_request",
      {
        method: "POST",
        path: "/admin/discover/candidates/7/accept",
        body: { name: "orders_customer" },
        summary: "Accept the orders to customers relationship.",
      },
      ctx,
    );
    expect(ctx.confirm).toHaveBeenCalledWith(
      expect.objectContaining({
        message: "Accept the orders to customers relationship.",
        detail: 'POST /admin/discover/candidates/7/accept\n{\n  "name": "orders_customer"\n}',
      }),
    );
    expect(fetchSpy).toHaveBeenCalledWith("/admin/discover/candidates/7/accept", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: '{"name":"orders_customer"}',
    });
    // The change sent, the screens showing what it changed read again (pollyWrites.ts).
    expect(ctx.changed).toHaveBeenCalledWith("/admin/discover/candidates/7/accept");
  });

  it("reads the screens again after a change the route refused", async () => {
    const ctx = context(true);
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response("no", { status: 409, statusText: "Conflict" }),
    );
    const result = await executeClientTool(
      "admin_request",
      {
        method: "PATCH",
        path: "/admin/glossary/terms/41",
        body: { definition: "x" },
        summary: "x",
      },
      ctx,
    );
    expect(result.success).toBe(false);
    expect(ctx.changed).toHaveBeenCalledWith("/admin/glossary/terms/41");
  });

  it("sends nothing when the user cancels a change", async () => {
    const ctx = context(false);
    const fetchSpy = vi.spyOn(globalThis, "fetch");
    const result = await executeClientTool(
      "admin_request",
      { method: "DELETE", path: "/admin/discover/candidates/rejected", summary: "Clear them." },
      ctx,
    );
    expect(fetchSpy).not.toHaveBeenCalled();
    expect(result.message).toBe("Cancelled by the user.");
    expect(ctx.changed).not.toHaveBeenCalled();
  });

  it("asks the user for the file a route uploads and sends its bytes, named in the path", async () => {
    const file = new File(["data"], "my code.tar.gz");
    const ctx = context(true, file);
    const fetchSpy = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValue(new Response("{}", { status: 200, statusText: "OK" }));
    await executeClientTool(
      "admin_request",
      {
        method: "POST",
        path: "/admin/orgs/acme/code-uploads/archive?filename={filename}",
        upload: true,
        summary: "Upload the code archive.",
      },
      ctx,
    );
    expect(ctx.chooseFile).toHaveBeenCalledWith("Upload the code archive.");
    expect(fetchSpy).toHaveBeenCalledWith(
      "/admin/orgs/acme/code-uploads/archive?filename=my%20code.tar.gz",
      {
        method: "POST",
        headers: { "Content-Type": "application/octet-stream" },
        body: file,
      },
    );
  });

  it("sends nothing when the user chooses no file", async () => {
    const ctx = context(true, null);
    const fetchSpy = vi.spyOn(globalThis, "fetch");
    const result = await executeClientTool(
      "admin_request",
      { method: "POST", path: "/admin/x?filename={filename}", upload: true, summary: "Up." },
      ctx,
    );
    expect(fetchSpy).not.toHaveBeenCalled();
    expect(result.message).toBe("Cancelled by the user: no file was chosen.");
  });

  // REQ-1984: code Polly wrote (upload_code), handed as its files and their zip archive.
  const handedCode = {
    method: "POST",
    path: "/admin/orgs/acme/code-uploads/archive?filename=code.zip",
    summary: "Upload the orders code source.",
    files: { "orders_source.py": "def orders(region):\n    return []\n" },
    archive: btoa("PK\u0003\u0004zip"),
  };

  it("shows the code it was handed, then sends its archive once confirmed", async () => {
    const ctx = context(true);
    const fetchSpy = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValue(new Response('{"content_hash": "h"}', { status: 200, statusText: "OK" }));
    const result = await executeClientTool("admin_request", handedCode, ctx);
    expect(ctx.confirm).toHaveBeenCalledWith({
      title: "Make this change?",
      message: "Upload the orders code source.",
      detail:
        "POST /admin/orgs/acme/code-uploads/archive?filename=code.zip\n" +
        "--- orders_source.py ---\ndef orders(region):\n    return []\n",
    });
    expect(ctx.chooseFile).not.toHaveBeenCalled();
    const [path, init] = fetchSpy.mock.calls[0];
    expect(path).toBe("/admin/orgs/acme/code-uploads/archive?filename=code.zip");
    expect(init?.headers).toEqual({ "Content-Type": "application/zip" });
    expect(Array.from(init?.body as Uint8Array)).toEqual(
      Array.from("PK\u0003\u0004zip", (c) => c.charCodeAt(0)),
    );
    expect(result).toEqual({ success: true, message: '200 OK\n{"content_hash": "h"}' });
  });

  it("sends no handed code when the user cancels", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch");
    const result = await executeClientTool("admin_request", handedCode, context(false));
    expect(fetchSpy).not.toHaveBeenCalled();
    expect(result.message).toBe("Cancelled by the user.");
  });

  it.each(["https://elsewhere.example/x", "//elsewhere.example/x", "admin/x"])(
    "refuses %s, which is not one of the app's own routes",
    async (path) => {
      const fetchSpy = vi.spyOn(globalThis, "fetch");
      const result = await executeClientTool(
        "admin_request",
        { method: "GET", path, summary: "x" },
        context(true),
      );
      expect(result.success).toBe(false);
      expect(fetchSpy).not.toHaveBeenCalled();
    },
  );
});

// Issue 468: a refused change was marked done, its reason shown nowhere, and put to the person again.
describe("a change the server refuses", () => {
  afterEach(() => vi.restoreAllMocks());

  const RELATE =
    "mutation Relate($input: RelationshipInput!) { createRelationship(input: $input) { success message code } }";
  const relate = (input: Record<string, unknown>, mutation = RELATE) => ({
    mutation,
    variables: { input },
    summary: "Relate visits to pets.",
  });
  const byNumber = { id: "visits-to-pets", sourceTableId: "305", parameters: [{ a: 1, b: 2 }] };
  const byName = { ...byNumber, sourceTableId: "pet_visits" };
  const answering = (ctx: ClientToolContext, ...answers: Record<string, unknown>[]) => {
    const sent = vi.mocked(ctx.runAdminMutation);
    for (const data of answers)
      sent.mockResolvedValueOnce({ success: true, message: JSON.stringify(data), data });
    return sent;
  };
  const refused = { createRelationship: { success: false, message: "Table '305' is unknown" } };
  const made = { createRelationship: { success: true, message: "Saved" } };

  it("is refused with the server's reason when its answer's success is false", async () => {
    const ctx = context(true);
    answering(ctx, refused);
    const result = await executeClientTool("admin_mutation", relate(byNumber), ctx);
    expect(result).toMatchObject({ success: false, refused: "Table '305' is unknown" });
    expect(result.message).toContain("Table '305' is unknown");
  });

  it("is not put to the person again, however its arguments are written", async () => {
    const ctx = context(true);
    const sent = answering(ctx, refused);
    await executeClientTool("admin_mutation", relate(byNumber), ctx);
    const reordered = { parameters: [{ b: 2, a: 1 }], sourceTableId: "305", id: "visits-to-pets" };
    const inline =
      'mutation { again: createRelationship(input: {parameters: [{b: 2, a: 1}], id: "visits-to-pets", sourceTableId: "305"}) { success } }';
    for (const same of [
      relate(byNumber),
      relate(reordered),
      { mutation: inline, summary: "Again." },
    ]) {
      const result = await executeClientTool("admin_mutation", same, ctx);
      expect(result.success).toBe(false);
      expect(result.message).toContain("Table '305' is unknown");
    }
    expect(ctx.confirm).toHaveBeenCalledTimes(1);
    expect(sent).toHaveBeenCalledTimes(1);
  });

  it("is put right by a corrected one, confirmed with why the last was refused", async () => {
    const ctx = context(true);
    answering(ctx, refused, made);
    await executeClientTool("admin_mutation", relate(byNumber), ctx);
    const result = await executeClientTool("admin_mutation", relate(byName), ctx);
    expect(ctx.confirm).toHaveBeenNthCalledWith(1, expect.not.objectContaining({ refused: "" }));
    expect(vi.mocked(ctx.confirm).mock.calls[0][0]).not.toHaveProperty("refused");
    expect(vi.mocked(ctx.confirm).mock.calls[1][0].refused).toBe("Table '305' is unknown");
    expect(result.success).toBe(true);
  });

  it("is told once to a person without the right, an error of the API", async () => {
    const ctx = context(true);
    const reason = "create_relationship is required";
    vi.mocked(ctx.runAdminMutation).mockResolvedValueOnce({
      success: false,
      message: reason,
      refused: reason,
    });
    const first = await executeClientTool("admin_mutation", relate(byName), ctx);
    expect(first.refused).toBe(reason);
    const again = await executeClientTool("admin_mutation", relate(byName), ctx);
    expect(again.message).toContain(reason);
    expect(ctx.confirm).toHaveBeenCalledTimes(1);
  });

  it("may be proposed again once another change is made, or the person asks again", async () => {
    const ctx = context(true);
    answering(ctx, refused, made, refused, made);
    await executeClientTool("admin_mutation", relate(byNumber), ctx);
    await executeClientTool("admin_mutation", relate(byName), ctx);
    await executeClientTool("admin_mutation", relate(byNumber), ctx);
    expect(ctx.confirm).toHaveBeenCalledTimes(3);
    ctx.refusals.asked();
    await executeClientTool("admin_mutation", relate(byNumber), ctx);
    expect(ctx.confirm).toHaveBeenCalledTimes(4);
    expect(vi.mocked(ctx.confirm).mock.calls[3][0]).not.toHaveProperty("refused");
  });

  it("is not one the person cancelled, nor one that never reached the server", async () => {
    const ctx = context(true);
    vi.mocked(ctx.confirm).mockResolvedValueOnce(false);
    vi.mocked(ctx.runAdminMutation).mockResolvedValueOnce({ success: false, message: "offline" });
    for (let i = 0; i < 3; i++) await executeClientTool("admin_mutation", relate(byName), ctx);
    expect(ctx.confirm).toHaveBeenCalledTimes(3);
  });

  it("is found among several made in one action, and in a bulk delete", async () => {
    const ctx = context(true);
    answering(
      ctx,
      {
        createRelationships: [
          { id: "a", result: { success: true, message: "Saved" } },
          { id: "b", result: { success: false, message: "Alias taken" } },
        ],
      },
      { deleteTables: { deleted: ["x"], refused: [{ name: "y", reason: "in use" }] } },
    );
    const several = await executeClientTool(
      "admin_mutation",
      {
        mutation: "mutation { createRelationships(inputs: []) { id result { success message } } }",
      },
      ctx,
    );
    expect(several).toMatchObject({ success: false, refused: "Alias taken" });
    const bulk = await executeClientTool(
      "admin_mutation",
      { mutation: "mutation { deleteTables(ids: [1]) { deleted refused { name reason } } }" },
      ctx,
    );
    expect(bulk).toMatchObject({ success: false, refused: "y: in use" });
  });

  it("is never taken as made when the mutation did not ask for the outcome", async () => {
    const ctx = context(true);
    answering(ctx, { createRelationship: { __typename: "MutationResult", message: "?" } });
    const result = await executeClientTool("admin_mutation", relate(byName), ctx);
    expect(result.success).toBe(false);
    expect(result.message).toContain("is not known");
  });

  it("holds for a REST route as for a mutation", async () => {
    const ctx = context(true);
    const sent = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(
        new Response('{"detail": "The name is taken"}', {
          status: 409,
          headers: { "content-type": "application/json" },
        }),
      )
      .mockResolvedValueOnce(
        new Response('{"success": false, "message": "No such mode"}', {
          status: 200,
          headers: { "content-type": "application/json" },
        }),
      );
    const change = (name: string) => ({
      method: "PATCH",
      path: "/admin/glossary/terms/41",
      body: { name },
      summary: "Rename it.",
    });
    const first = await executeClientTool("admin_request", change("a"), ctx);
    expect(first).toMatchObject({ success: false, refused: "The name is taken" });
    await executeClientTool("admin_request", change("a"), ctx);
    expect(sent).toHaveBeenCalledTimes(1);
    const second = await executeClientTool("admin_request", change("b"), ctx);
    expect(vi.mocked(ctx.confirm).mock.calls[1][0].refused).toBe("The name is taken");
    expect(second).toMatchObject({ success: false, refused: "No such mode" });
  });
});
