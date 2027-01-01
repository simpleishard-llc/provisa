// Copyright (c) 2026 Kenneth Stott
// Canary: d2ce9d2e-e144-4e1f-af7c-048d6ff3c4d2
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2006: a visit to a live demo is counted with the link that brought it, and once a query is
// run in it, that one was. Only a visitor's own tab says so.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { endVisit } from "../lib/browserStorage";
import { cameFrom, forgetQueryRun, noteQueryRun } from "../lib/demoVisit";
import { adoptSandboxTokenFromLocation } from "../lib/sandboxSession";

const from = (search: string, referrer = "") =>
  cameFrom(new URLSearchParams(search), referrer, "cloud.provisa.dev");

describe("the link a visit came from", () => {
  it("is the link's own label, before the site that held it", () => {
    expect(from("from=hn", "https://news.ycombinator.com/")).toBe("hn");
  });

  it("is the site that held the link when it has no label", () => {
    expect(from("", "https://news.ycombinator.com/item?id=1")).toBe("news.ycombinator.com");
  });

  it("is direct when nothing names one", () => {
    expect(from("")).toBe("direct");
    // The waking page refreshing itself, and an ended sandbox offering its demo again.
    expect(from("", "https://cloud.provisa.dev/demos/files")).toBe("direct");
    expect(from("", "https://sbx0123456789ab.provisa.dev/")).toBe("direct");
  });

  it("never carries a label the server refuses, so a mistyped link still opens the demo", () => {
    expect(from("from=someone@bank.com")).toBe("direct");
    expect(from(`from=${"x".repeat(65)}`, "https://example.com/")).toBe("example.com");
  });
});

describe("a query run in a visit", () => {
  const fetched = vi.fn();
  beforeEach(() => {
    sessionStorage.clear();
    forgetQueryRun();
    fetched.mockReset().mockResolvedValue(new Response(null, { status: 204 }));
    vi.stubGlobal("fetch", fetched);
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    endVisit();
  });
  const visit = () =>
    adoptSandboxTokenFromLocation({
      hash: "#provisa_sandbox=tok-1&provisa_sandbox_org=sbx-1",
      pathname: "/",
      search: "",
    } as Location);

  it("is said once", async () => {
    visit();
    await noteQueryRun();
    await noteQueryRun();
    expect(fetched).toHaveBeenCalledTimes(1);
    expect(fetched).toHaveBeenCalledWith("/sandboxes/queried", { method: "POST" });
  });

  it("is said again by the next query when it was not taken", async () => {
    visit();
    const logged = vi.spyOn(console, "error").mockImplementation(() => {});
    fetched.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await noteQueryRun();
    await noteQueryRun();
    expect(fetched).toHaveBeenCalledTimes(2);
    expect(logged).toHaveBeenCalledTimes(1);
    logged.mockRestore();
  });

  it("is never said outside a demo visit", async () => {
    await noteQueryRun();
    expect(fetched).not.toHaveBeenCalled();
  });
});
