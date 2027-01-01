// Copyright (c) 2026 Kenneth Stott
// Canary: bbfac309-4e92-43be-b90b-b469dd9c2403
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2006: a demo sandbox is opened from /demos/<name> with no sign-in and handed to its own
// address with the visitor's token; its welcome notice names every limit it runs under, each with
// the value the settings that enforce it hold.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Route, Routes } from "react-router-dom";
import { render, screen, waitFor } from "../test-utils/render";
import type { OrgMembership } from "../types/auth";

vi.mock("../api/demoSandbox", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/demoSandbox")>()),
  openDemoSandbox: vi.fn(),
  fetchDemoStatus: vi.fn(),
  fetchSandboxLimits: vi.fn(),
}));
vi.mock("../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/admin")>()),
  acknowledgeJoin: vi.fn(),
  leaveOrg: vi.fn(),
}));
const mockAuth: { orgMemberships: OrgMembership[]; refresh: ReturnType<typeof vi.fn> } = {
  orgMemberships: [],
  refresh: vi.fn(),
};
vi.mock("../context/AuthContext", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../context/AuthContext")>()),
  useAuth: () => mockAuth,
}));

import {
  fetchDemoStatus,
  fetchSandboxLimits,
  openDemoSandbox,
  SandboxRefused,
} from "../api/demoSandbox";
import { JoinNotice } from "../components/JoinNotice";
import { DemoOpenPage } from "../pages/demos/DemoOpenPage";
import {
  adoptSandboxTokenFromLocation,
  sandboxDestination,
  sandboxToken,
} from "../lib/sandboxSession";
import { storedToken } from "../lib/sessionToken";
import { endVisit } from "../lib/browserStorage";
import { onDeclaredBaseDomain } from "./declaredBaseDomain";

const assign = vi.fn();
// cloud.provisa.dev, which declares provisa.dev: a sandbox is reached at its own subdomain of it.
onDeclaredBaseDomain("provisa.dev");

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(openDemoSandbox).mockReset();
  vi.mocked(fetchDemoStatus).mockReset();
  Object.defineProperty(window, "location", {
    configurable: true,
    value: {
      ...window.location,
      assign,
      hostname: "cloud.provisa.dev",
      protocol: "https:",
      port: "",
    },
  });
  endVisit();
});

function openAt(name: string) {
  render(
    <Routes>
      <Route path="/demos/:name" element={<DemoOpenPage />} />
    </Routes>,
    { initialEntries: [`/demos/${name}`] },
  );
}

/** Moves the fake clock on, and returns with what its timers set drawn. React draws on the real
 * event loop, which a moved clock does not wait for: without act, an assertion straight after the
 * move reads the page either before or after the draw, as the host's load has it. */
async function advance(ms: number) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

describe("the live demo link", () => {
  it("opens a sandbox and goes to its own address with the visitor's token", async () => {
    vi.mocked(openDemoSandbox).mockResolvedValue({
      org_id: "sbx0123456789ab",
      demo: "weblogs",
      token: "provisa_pat_abc",
    });
    openAt("weblogs");
    await waitFor(() =>
      expect(assign).toHaveBeenCalledWith(
        "https://sbx0123456789ab.provisa.dev/#provisa_sandbox=provisa_pat_abc",
      ),
    );
    expect(openDemoSandbox).toHaveBeenCalledWith("weblogs", expect.any(String), "direct");
  });

  it("shows a full house as the server words it, and tries again on request", async () => {
    vi.mocked(openDemoSandbox).mockRejectedValueOnce(
      new SandboxRefused("Every demo sandbox is in use. Try again shortly.", "sandbox.at_capacity"),
    );
    vi.mocked(openDemoSandbox).mockResolvedValueOnce({
      org_id: "sbx0123456789ab",
      demo: "weblogs",
      token: "t",
    });
    openAt("weblogs");
    expect(await screen.findByTestId("demo-open-refused")).toHaveTextContent("in use");
    await userEvent.click(screen.getByTestId("demo-open-retry"));
    await waitFor(() => expect(assign).toHaveBeenCalled());
  });

  it("waits for a demo still starting, asking its status, and opens it once it is ready", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      vi.mocked(openDemoSandbox).mockRejectedValueOnce(
        new SandboxRefused("Weblogs is still being prepared.", "sandbox.demo_not_ready"),
      );
      vi.mocked(openDemoSandbox).mockResolvedValueOnce({
        org_id: "sbx0123456789ab",
        demo: "weblogs",
        token: "t",
      });
      const status = { demo: "weblogs", state: "building", places_free: 3, queued: null };
      vi.mocked(fetchDemoStatus)
        .mockResolvedValueOnce({ ...status, ready: false })
        .mockResolvedValueOnce({ ...status, state: "ready", ready: true });
      openAt("weblogs");
      expect(await screen.findByTestId("demo-open-starting")).toHaveTextContent(
        "Starting this demo",
      );
      expect(screen.queryByTestId("demo-open-refused")).toBeNull();
      await advance(5000);
      expect(fetchDemoStatus).toHaveBeenCalledTimes(1);
      expect(openDemoSandbox).toHaveBeenCalledTimes(1);
      await advance(5000);
      await waitFor(() => expect(assign).toHaveBeenCalled());
      expect(fetchDemoStatus).toHaveBeenCalledWith("weblogs", expect.any(String));
      expect(openDemoSandbox).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it("stops waiting on a real error from the status, naming it", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      vi.mocked(openDemoSandbox).mockRejectedValueOnce(
        new SandboxRefused("Weblogs is still being prepared.", "sandbox.demo_not_ready"),
      );
      vi.mocked(fetchDemoStatus).mockRejectedValueOnce(
        new SandboxRefused("There is no published demo named weblogs.", "sandbox.unknown_demo"),
      );
      openAt("weblogs");
      await screen.findByTestId("demo-open-starting");
      await advance(5000);
      expect(await screen.findByTestId("demo-open-refused")).toHaveTextContent(
        "no published demo named weblogs",
      );
      expect(screen.queryByTestId("demo-open-retry")).toBeNull();
      expect(assign).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });

  it("stops waiting on a demo whose stores could not be started, offering a retry", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      vi.mocked(openDemoSandbox).mockRejectedValueOnce(
        new SandboxRefused("Weblogs is still being prepared.", "sandbox.demo_not_ready"),
      );
      vi.mocked(fetchDemoStatus).mockRejectedValueOnce(
        new SandboxRefused(
          "Weblogs could not be started; try again in a few minutes",
          "sandbox.demo_stores_failed",
        ),
      );
      vi.mocked(openDemoSandbox).mockResolvedValueOnce({
        org_id: "sbx0123456789ab",
        demo: "weblogs",
        token: "t",
      });
      openAt("weblogs");
      await screen.findByTestId("demo-open-starting");
      await advance(5000);
      expect(await screen.findByTestId("demo-open-refused")).toHaveTextContent(
        "could not be started",
      );
      expect(screen.queryByTestId("demo-open-starting")).toBeNull();
      await userEvent.click(screen.getByTestId("demo-open-retry"));
      await waitFor(() => expect(assign).toHaveBeenCalled());
      expect(openDemoSandbox).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it.each([
    ["front_door.coordinator_waking", "The server is waking up"],
    ["front_door.coordinator_updating", "The server is being updated"],
    ["sandbox.starting", "The demo server is starting"],
    ["sandbox.demo_not_ready", "Starting this demo"],
  ])("keeps waiting across %s, saying what is happening", async (code, said) => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      vi.mocked(openDemoSandbox).mockRejectedValueOnce(new SandboxRefused("Wait.", code));
      vi.mocked(openDemoSandbox).mockResolvedValueOnce({
        org_id: "sbx0123456789ab",
        demo: "weblogs",
        token: "t",
      });
      const status = { demo: "weblogs", state: "ready", places_free: 3, queued: null };
      vi.mocked(fetchDemoStatus)
        .mockRejectedValueOnce(new SandboxRefused("Wait.", code))
        .mockResolvedValueOnce({ ...status, ready: true });
      openAt("weblogs");
      expect(await screen.findByText(new RegExp(said))).toBeInTheDocument();
      await advance(5000);
      expect(screen.getByText(new RegExp(said))).toBeInTheDocument();
      expect(screen.queryByTestId("demo-open-refused")).toBeNull();
      expect(screen.getByTestId("demo-open-cold-start")).toHaveTextContent(
        "usually starts in under a minute, or in up to three minutes when the demo server is busy",
      );
      expect(screen.getByTestId("demo-open-progress")).toBeInTheDocument();
      await advance(5000);
      await waitFor(() => expect(assign).toHaveBeenCalled());
    } finally {
      vi.useRealTimers();
    }
  });

  it("moves on as the wait moves from one stage to the next, and counts the time", async () => {
    // The clock moves only as advance() moves it: the elapsed time is asserted to the second.
    vi.useFakeTimers();
    try {
      vi.mocked(openDemoSandbox).mockRejectedValueOnce(
        new SandboxRefused("Wait.", "front_door.coordinator_waking"),
      );
      vi.mocked(fetchDemoStatus)
        .mockRejectedValueOnce(new SandboxRefused("Wait.", "sandbox.starting"))
        .mockResolvedValue({
          demo: "w",
          state: "building",
          places_free: 3,
          queued: null,
          ready: false,
        });
      openAt("weblogs");
      await advance(0);
      expect(screen.getByText(/The server is waking up/)).toBeInTheDocument();
      await advance(5000);
      expect(screen.getByText(/The demo server is starting/)).toBeInTheDocument();
      await advance(5000);
      expect(screen.getByText(/Starting this demo/)).toBeInTheDocument();
      expect(screen.getByTestId("demo-open-elapsed")).toHaveTextContent("0:10");
    } finally {
      vi.useRealTimers();
    }
  });

  it("waits through a connection lost while the server restarts", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      vi.mocked(openDemoSandbox).mockRejectedValueOnce(new TypeError("Failed to fetch"));
      vi.mocked(fetchDemoStatus).mockRejectedValueOnce(
        new SandboxRefused("API unavailable", null, 502),
      );
      vi.mocked(fetchDemoStatus).mockResolvedValueOnce({
        demo: "w",
        state: "ready",
        places_free: 3,
        queued: null,
        ready: true,
      });
      vi.mocked(openDemoSandbox).mockResolvedValueOnce({
        org_id: "sbx0123456789ab",
        demo: "weblogs",
        token: "t",
      });
      openAt("weblogs");
      await screen.findByText(/Reaching the server/);
      expect(screen.queryByTestId("demo-open-refused")).toBeNull();
      await advance(10000);
      await waitFor(() => expect(assign).toHaveBeenCalled());
    } finally {
      vi.useRealTimers();
    }
  });

  it("opens again now and then, whatever the status says", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      vi.mocked(openDemoSandbox).mockRejectedValue(
        new SandboxRefused("Wait.", "sandbox.demo_not_ready"),
      );
      vi.mocked(fetchDemoStatus).mockResolvedValue({
        demo: "w",
        state: "unknown",
        places_free: 3,
        queued: null,
        ready: false,
      });
      openAt("weblogs");
      await screen.findByTestId("demo-open-starting");
      await advance(61000);
      expect(vi.mocked(openDemoSandbox).mock.calls.length).toBeGreaterThanOrEqual(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it("names a server that failed to start, with a retry", async () => {
    vi.mocked(openDemoSandbox).mockRejectedValueOnce(
      new SandboxRefused("The demo server could not be started.", "sandbox.failed_to_start"),
    );
    openAt("weblogs");
    expect(await screen.findByTestId("demo-open-refused")).toHaveTextContent(
      "could not be started",
    );
    expect(screen.getByTestId("demo-open-retry")).toBeInTheDocument();
  });

  it("names a demo that could not be prepared, with a retry", async () => {
    vi.mocked(openDemoSandbox).mockRejectedValueOnce(
      new SandboxRefused("This demo could not be prepared.", "sandbox.demo_failed"),
    );
    openAt("weblogs");
    expect(await screen.findByTestId("demo-open-refused")).toHaveTextContent("could not be");
    expect(screen.getByTestId("demo-open-retry")).toBeInTheDocument();
  });

  it("does not give up inside the real wait, and names it when it does", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      vi.mocked(openDemoSandbox).mockRejectedValue(new SandboxRefused("Wait.", "sandbox.starting"));
      vi.mocked(fetchDemoStatus).mockRejectedValue(new SandboxRefused("Wait.", "sandbox.starting"));
      openAt("weblogs");
      await screen.findByTestId("demo-open-starting");
      await advance(29 * 60 * 1000);
      expect(screen.queryByTestId("demo-open-refused")).toBeNull();
      await advance(2 * 60 * 1000);
      expect(await screen.findByTestId("demo-open-refused")).toHaveTextContent("did not open");
      expect(screen.getByTestId("demo-open-retry")).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  }, 30000);

  it("says the visitor's place in line while the open waits for a demo server, then gives way to the start", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      let open: (opened: { org_id: string; demo: string; token: string }) => void = () => {};
      vi.mocked(openDemoSandbox).mockReturnValueOnce(
        new Promise((resolve) => {
          open = resolve;
        }),
      );
      const status = { demo: "weblogs", state: "ready", places_free: 3, ready: true };
      vi.mocked(fetchDemoStatus)
        .mockResolvedValueOnce({ ...status, queued: { position: 3, estimated_seconds: 150 } })
        .mockResolvedValueOnce({ ...status, queued: { position: 1, estimated_seconds: 50 } })
        .mockResolvedValue({ ...status, queued: null });
      openAt("weblogs");
      await advance(5000);
      expect(await screen.findByTestId("demo-open-queued-headline")).toHaveTextContent(
        "Our demos are popular right now.",
      );
      expect(screen.getByTestId("demo-open-queued-place")).toHaveTextContent(
        "You're #3 in line — your demo starts by itself in about 3 minutes.",
      );
      expect(screen.getByTestId("demo-open-queued-keep-open")).toHaveTextContent(
        "Keep this page open; there's nothing you need to do.",
      );
      // A normal wait, not a fault: no alert, no error colour, no progress bar.
      expect(screen.queryByTestId("demo-open-refused")).toBeNull();
      expect(screen.queryByRole("alert")).toBeNull();
      expect(screen.queryByTestId("demo-open-progress")).toBeNull();
      // Each status ask names this open by the ticket it was sent with.
      const [[, ticket]] = vi.mocked(openDemoSandbox).mock.calls;
      expect(fetchDemoStatus).toHaveBeenCalledWith("weblogs", ticket);
      await advance(5000);
      expect(screen.getByTestId("demo-open-queued-place")).toHaveTextContent(
        "You're #1 in line — your demo starts by itself in about 1 minute.",
      );
      // Its start has begun: the preparing progress again.
      await advance(5000);
      await waitFor(() => expect(screen.queryByTestId("demo-open-queued")).toBeNull());
      expect(screen.getByTestId("demo-open-starting")).toBeInTheDocument();
      expect(screen.getByTestId("demo-open-progress")).toBeInTheDocument();
      open({ org_id: "sbx0123456789ab", demo: "weblogs", token: "t" });
      await waitFor(() => expect(assign).toHaveBeenCalled());
      expect(openDemoSandbox).toHaveBeenCalledTimes(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it("says the place alone while there are too few recent starts to estimate from", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      vi.mocked(openDemoSandbox).mockReturnValueOnce(new Promise(() => {}));
      vi.mocked(fetchDemoStatus).mockResolvedValue({
        demo: "weblogs",
        state: "ready",
        places_free: 3,
        ready: true,
        queued: { position: 2, estimated_seconds: null },
      });
      openAt("weblogs");
      await advance(5000);
      expect(await screen.findByTestId("demo-open-queued-place")).toHaveTextContent(
        "You're #2 in line — your demo starts by itself.",
      );
      expect(screen.getByTestId("demo-open-queued-place")).not.toHaveTextContent("minute");
    } finally {
      vi.useRealTimers();
    }
  });

  it("says the place when a demo not ready waits for its turn to be prepared", async () => {
    vi.mocked(openDemoSandbox).mockRejectedValueOnce(
      new SandboxRefused("Still being prepared.", "sandbox.demo_not_ready", 503, {
        demo: "weblogs",
        position: 2,
        estimated_seconds: 60,
      }),
    );
    openAt("weblogs");
    expect(await screen.findByTestId("demo-open-queued-place")).toHaveTextContent(
      "You're #2 in line — your demo starts by itself in about 1 minute.",
    );
    expect(screen.queryByTestId("demo-open-cold-start")).toBeNull();
  });

  it("says the place when the demo's own server waits in line, and opens once it is ready", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const queuedRefusal = () =>
        new SandboxRefused("Our demos are popular right now.", "sandbox.demo_queued", 503, {
          demo: "weblogs",
          position: 4,
          estimated_seconds: null,
        });
      vi.mocked(openDemoSandbox).mockRejectedValueOnce(queuedRefusal());
      vi.mocked(openDemoSandbox).mockResolvedValueOnce({
        org_id: "sbx0123456789ab",
        demo: "weblogs",
        token: "t",
      });
      vi.mocked(fetchDemoStatus)
        .mockRejectedValueOnce(queuedRefusal())
        .mockRejectedValueOnce(
          new SandboxRefused("Still being prepared.", "sandbox.demo_not_ready"),
        )
        .mockResolvedValueOnce({
          demo: "weblogs",
          state: "ready",
          places_free: 3,
          ready: true,
          queued: null,
        });
      openAt("weblogs");
      expect(await screen.findByTestId("demo-open-queued-place")).toHaveTextContent(
        "You're #4 in line — your demo starts by itself.",
      );
      await advance(5000);
      expect(screen.getByTestId("demo-open-queued-place")).toHaveTextContent("#4");
      await advance(5000);
      await waitFor(() => expect(screen.queryByTestId("demo-open-queued")).toBeNull());
      expect(screen.getByTestId("demo-open-starting")).toHaveTextContent("Starting this demo");
      await advance(5000);
      await waitFor(() => expect(assign).toHaveBeenCalled());
    } finally {
      vi.useRealTimers();
    }
  });

  it("offers no retry for a demo that does not exist", async () => {
    vi.mocked(openDemoSandbox).mockRejectedValue(
      new SandboxRefused("There is no published demo named nope.", "sandbox.unknown_demo"),
    );
    openAt("nope");
    expect(await screen.findByTestId("demo-open-refused")).toHaveTextContent("nope");
    expect(screen.queryByTestId("demo-open-retry")).toBeNull();
  });
});

describe("the live demo link in a background tab", () => {
  const status = { demo: "weblogs", state: "building", places_free: 3, queued: null };

  function tabShown(visible: boolean) {
    Object.defineProperty(document, "visibilityState", {
      configurable: true,
      get: () => (visible ? "visible" : "hidden"),
    });
  }

  /** The demo is not ready at its first status and ready at every one after. */
  function readyAfterOneCheck() {
    vi.mocked(openDemoSandbox)
      .mockRejectedValueOnce(new SandboxRefused("Wait.", "sandbox.demo_not_ready"))
      .mockResolvedValueOnce({ org_id: "sbx0123456789ab", demo: "weblogs", token: "t" });
    vi.mocked(fetchDemoStatus)
      .mockResolvedValueOnce({ ...status, ready: false })
      .mockResolvedValue({ ...status, state: "ready", ready: true });
  }

  afterEach(() => {
    // The skipped-timer test wraps the fake setTimeout: unwrap it before the real timers return.
    vi.restoreAllMocks();
    vi.useRealTimers();
    tabShown(true);
  });

  it("opens the demo on the first check after it is ready while the tab is hidden", async () => {
    vi.useFakeTimers();
    tabShown(false);
    vi.mocked(openDemoSandbox)
      .mockRejectedValueOnce(new SandboxRefused("Wait.", "sandbox.demo_not_ready"))
      .mockResolvedValueOnce({ org_id: "sbx0123456789ab", demo: "weblogs", token: "t" });
    vi.mocked(fetchDemoStatus).mockResolvedValue({ ...status, state: "ready", ready: true });
    openAt("weblogs");
    await advance(5000);
    expect(fetchDemoStatus).toHaveBeenCalledTimes(1);
    expect(assign).toHaveBeenCalledTimes(1);
  });

  it("checks again at once when the tab is shown, and opens the ready demo", async () => {
    vi.useFakeTimers();
    tabShown(false);
    readyAfterOneCheck();
    openAt("weblogs");
    await advance(5000);
    expect(fetchDemoStatus).toHaveBeenCalledTimes(1);
    await advance(1000);
    expect(assign).not.toHaveBeenCalled();
    tabShown(true);
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await advance(0);
    expect(fetchDemoStatus).toHaveBeenCalledTimes(2);
    expect(assign).toHaveBeenCalledTimes(1);
  });

  it("checks again at once when the window gets focus, and opens the ready demo", async () => {
    vi.useFakeTimers();
    tabShown(false);
    readyAfterOneCheck();
    openAt("weblogs");
    await advance(5000);
    await advance(1000);
    expect(assign).not.toHaveBeenCalled();
    tabShown(true);
    await act(async () => {
      window.dispatchEvent(new Event("focus"));
    });
    await advance(0);
    expect(fetchDemoStatus).toHaveBeenCalledTimes(2);
    expect(assign).toHaveBeenCalledTimes(1);
  });

  it("does not leave a ready demo unopened when the browser skips the poll's own timer", async () => {
    vi.useFakeTimers();
    tabShown(false);
    readyAfterOneCheck();
    // A hidden tab's browser holds back the 5-second wait between checks: that timer never fires.
    const timeout = window.setTimeout;
    vi.spyOn(window, "setTimeout").mockImplementation(((
      handler: TimerHandler,
      ms?: number,
      ...rest: unknown[]
    ) => (ms === 5000 ? 0 : timeout(handler, ms, ...rest))) as typeof window.setTimeout);
    openAt("weblogs");
    await advance(6000);
    expect(fetchDemoStatus).toHaveBeenCalledTimes(1);
    await advance(6000);
    expect(fetchDemoStatus).toHaveBeenCalledTimes(2);
    expect(assign).toHaveBeenCalledTimes(1);
  });
});

describe("the public invite's sandbox", () => {
  it("opens on the sources page, where the visitor connects their own", async () => {
    vi.mocked(openDemoSandbox).mockResolvedValue({
      org_id: "sbx0123456789ab",
      demo: "starthere",
      token: "provisa_pat_abc",
    });
    openAt("starthere?for=own-data");
    expect(screen.getByRole("heading")).toHaveTextContent("Opening your sandbox");
    await waitFor(() =>
      expect(assign).toHaveBeenCalledWith(
        "https://sbx0123456789ab.provisa.dev/sources#provisa_sandbox=provisa_pat_abc",
      ),
    );
  });

  it("at capacity, asks the visitor to try again, as a demo's does", async () => {
    vi.mocked(openDemoSandbox).mockRejectedValue(
      new SandboxRefused(
        "Every demo sandbox is in use; try again shortly",
        "sandbox.at_capacity",
        503,
      ),
    );
    openAt("starthere?for=own-data");
    expect(await screen.findByTestId("demo-open-refused")).toHaveTextContent(/in use/);
    expect(screen.getByTestId("demo-open-retry")).toBeInTheDocument();
    expect(assign).not.toHaveBeenCalled();
  });
});

describe("the sandbox's own address", () => {
  it("keeps the token from the fragment as its bearer, and clears the fragment", () => {
    const replace = vi.spyOn(window.history, "replaceState");
    const location = { hash: "#provisa_sandbox=provisa_pat_xyz", pathname: "/", search: "" };
    expect(adoptSandboxTokenFromLocation(location as Location)).toBe(true);
    expect(sandboxToken()).toBe("provisa_pat_xyz");
    expect(storedToken()).toBe("provisa_pat_xyz");
    expect(replace).toHaveBeenCalledWith(null, "", "/");
  });

  it("on a host that names no org, names the sandbox's org beside the token", () => {
    expect(sandboxDestination("sbx01", "tok", null)).toBe(
      "/#provisa_sandbox=tok&provisa_sandbox_org=sbx01",
    );
  });
});

describe("the demo sandbox's welcome", () => {
  it("names every limit with the value its setting holds", async () => {
    vi.mocked(fetchSandboxLimits).mockResolvedValue({
      engine: "duckdb",
      memory_limit: 256 * 1024 ** 2,
      disk_limit: 512 * 1024 ** 2,
      idle_ttl: 3600,
      max_concurrent: 10,
    });
    mockAuth.orgMemberships = [
      {
        org_id: "sbx0123456789ab",
        org_name: "Web shop logs sandbox",
        joined_via: "admin",
        acknowledged: false,
      } as OrgMembership,
    ];
    render(<JoinNotice />);
    expect(await screen.findByTestId("join-notice-limit-memory")).toHaveTextContent("256");
    expect(screen.getByTestId("join-notice-limit-disk")).toHaveTextContent("512");
    expect(screen.getByTestId("join-notice-limit-idle")).toHaveTextContent("1 hour");
    expect(screen.getByTestId("join-notice-demo-sandbox")).toHaveTextContent("DuckDB");
    expect(screen.getByTestId("join-notice-demo-sandbox")).toHaveTextContent("read-only");
    expect(screen.getByTestId("join-notice-demo-sandbox")).toHaveTextContent("invite");
    expect(screen.getByTestId("join-notice-demo-sandbox")).toHaveTextContent("conflict");
    expect(screen.queryByTestId("join-notice-leave")).toBeNull();
  });
});
