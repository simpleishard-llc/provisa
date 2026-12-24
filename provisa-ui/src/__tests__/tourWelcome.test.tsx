// Copyright (c) 2026 Kenneth Stott
// Canary: ca980554-0fbe-47f6-8db0-cfe35507f225
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

/**
 * The tour is offered, not launched. These pin who gets asked and who stops being asked: once per
 * browser session, never after it has been taken, never again once the checkbox is ticked — and the
 * toolbar button still starts it either way, because that click is a request, not an offer.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { Link } from "react-router-dom";
import { render, screen, fireEvent, waitFor } from "../test-utils/render";

// REQ-2013: the org has every object the product tour's steps show.
vi.mock("../hooks/useOrgHas", async () => {
  const { STANDARD_DEMO_ORG } = await import("../test-utils/tourOrg");
  // One function, as the hook's useCallback gives: a new one each render re-runs the tour's step.
  const read = () => Promise.resolve(STANDARD_DEMO_ORG);
  return { useOrgHas: () => read };
});
vi.mock("../pageChunks", () => ({ prefetchAllPageChunks: () => Promise.resolve() }));
vi.mock("../hooks/useAdminQueries", () => ({ useTourPrefetch: () => () => Promise.resolve() }));

// The tour reads Polly's state to open it for steps that refer to Polly (REQ-1945); these suites do
// not exercise that, so the panel is closed with inert handlers.
vi.mock("../context/pollyState", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../context/pollyState")>()),
  usePolly: () => ({
    open: false,
    checkingConfig: false,
    unconfiguredReason: null,
    setUnconfiguredReason: () => {},
    openPolly: () => Promise.resolve(),
    closePolly: () => {},
  }),
}));

// Which org the viewer acts in, and whether the deployment has several.
const acting = vi.hoisted(() => ({ activeOrgId: "acme", multitenancy: true }));

// TourProvider now reads the signed-in rights to decide which steps this viewer is shown. These
// suites are about the offer and the recovery behaviour, not about gating, so the viewer holds
// every right the tour's steps name — the whole tour is on the itinerary and nothing is dropped.
vi.mock("../context/AuthContext", async () => {
  const { TOUR_STEPS } = await import("../tour/tourSteps");
  const capabilities = [
    ...new Set(TOUR_STEPS.flatMap((s) => (s.capability ? [s.capability] : []))),
  ];
  return { useAuth: () => ({ loading: false, capabilities, ...acting }) };
});

const {
  TourProvider,
  useTour,
  claimTourOffer,
  resolveTourOffer,
  tourDeclined,
  declineTour,
  resetTourStateForDemoSession,
} = await import("../tour/useTour");
const { TourWelcomeModal } = await import("../tour/TourWelcomeModal");
const { TourAutoStart } = await import("../tour/TourAutoStart");
const { TOUR_OFFERED_KEY, TOUR_SEEN_KEY } = await import("../tour/tourKeys");

/** Stands in for the navbar compass: a plain launch click, no offer involved. */
function Compass() {
  const { startTour, status } = useTour();
  return (
    <>
      <button type="button" onClick={() => startTour()}>
        launch
      </button>
      <div data-testid="status">{status ? status.kind : "idle"}</div>
    </>
  );
}

function renderModal(onClose = () => {}) {
  return render(
    <TourProvider>
      <TourWelcomeModal onClose={onClose} />
    </TourProvider>,
  );
}

describe("tour welcome offer", () => {
  beforeEach(() => {
    localStorage.clear();
    sessionStorage.clear();
  });

  it("offers once per browser session, once the offer has been answered", () => {
    expect(claimTourOffer()).toBe(true);
    resolveTourOffer();
    expect(claimTourOffer()).toBe(false);
  });

  // Acknowledging a join notice re-reads the identity, and the gate drops the shell while it does.
  // The offer was never answered, so it comes back with the shell instead of being spent.
  it("puts an unanswered offer back when the shell remounts", () => {
    expect(claimTourOffer()).toBe(true);
    expect(claimTourOffer()).toBe(true);
  });

  it("does not offer once the tour has been taken", () => {
    localStorage.setItem(TOUR_SEEN_KEY, "true");
    expect(claimTourOffer()).toBe(false);
  });

  it("stops offering for good once the checkbox is ticked", () => {
    const onClose = vi.fn();
    renderModal(onClose);
    fireEvent.click(screen.getByLabelText("Don't show this again"));
    fireEvent.click(screen.getByRole("button", { name: "Maybe later" }));

    expect(onClose).toHaveBeenCalled();
    expect(tourDeclined()).toBe(true);
    sessionStorage.clear(); // a fresh session, i.e. the next sign-in
    expect(claimTourOffer()).toBe(false);
  });

  it("keeps offering when the modal is dismissed without the checkbox", () => {
    renderModal();
    fireEvent.click(screen.getByRole("button", { name: "Maybe later" }));

    expect(tourDeclined()).toBe(false);
    expect(claimTourOffer()).toBe(true);
  });

  // The toolbar compass is an explicit request; the offer's off-switch has no say over it.
  it("still starts the tour from a declined state", async () => {
    declineTour();
    render(
      <TourProvider>
        <Compass />
      </TourProvider>,
    );
    fireEvent.click(screen.getByRole("button", { name: "launch" }));

    // The launch takes effect: the tour leaves idle and starts preparing.
    await waitFor(() => expect(screen.getByTestId("status")).not.toHaveTextContent("idle"));
    expect(tourDeclined()).toBe(true);
  });

  // A demo box is walked by a new visitor each session; the last one's "never again" is not theirs.
  it("clears the declined flag for a new demo visitor", () => {
    localStorage.setItem("provisa_tour_declined", "true");
    resetTourStateForDemoSession();
    expect(tourDeclined()).toBe(false);
  });
});

// REQ-1570: an invitation link opened while a session is already live lands on /register, which
// renders the sign-in form inside the app shell. The tour offered on top of it hides the one thing
// the person came to do.
describe("where the offer is made", () => {
  beforeEach(() => {
    localStorage.clear();
    sessionStorage.clear();
  });

  function renderAt(path: string) {
    return render(
      <TourProvider>
        <TourAutoStart demoMode={false} />
      </TourProvider>,
      { initialEntries: [path] },
    );
  }

  it("does not offer the tour over an invitation's sign-in form", () => {
    renderAt("/register?invite=94dcdf60");
    expect(screen.queryByText("Take the guided tour?")).toBeNull();
  });

  it("does not offer the tour on the login page", () => {
    renderAt("/login");
    expect(screen.queryByText("Take the guided tour?")).toBeNull();
  });

  it("leaves the offer intact for the page the person lands on next", () => {
    renderAt("/register?invite=94dcdf60");
    // The session was never marked offered, so the first product page still asks.
    expect(claimTourOffer()).toBe(true);
  });

  it("offers the tour on a product page", async () => {
    renderAt("/query");
    expect(await screen.findByText("Take the guided tour?")).toBeTruthy();
  });

  // REQ-1570 (amended 2026-12-24): a help link opens the documentation to be read; the tour offered
  // over it covers the page it opened.
  describe("on the documentation page", () => {
    /** The app's shape: one TourAutoStart that stays mounted while the pages under it change. */
    function renderApp(path: string, demoMode = false) {
      return render(
        <TourProvider>
          <TourAutoStart demoMode={demoMode} />
          <Compass />
          <Link to="/query">to query</Link>
          <Link to="/docs?page=sources">to docs</Link>
        </TourProvider>,
        { initialEntries: [path] },
      );
    }
    const offer = () => screen.queryByText("Take the guided tour?");
    // The open modal hides the page behind it from the accessibility tree, so links go by text.
    const go = (link: string) => fireEvent.click(screen.getByText(link));

    it.each([false, true])(
      "does not offer the tour in a new tab opened on it (demo server: %s)",
      (demoMode) => {
        renderApp("/docs?page=sources", demoMode);
        expect(offer()).toBeNull();
        expect(sessionStorage.getItem(TOUR_OFFERED_KEY)).toBeNull();
      },
    );

    it("makes the offer on the first other page", async () => {
      renderApp("/docs");
      expect(offer()).toBeNull();
      go("to query");
      expect(await screen.findByText("Take the guided tour?")).toBeTruthy();
    });

    it("takes an unanswered offer off the screen", async () => {
      renderApp("/query");
      expect(await screen.findByText("Take the guided tour?")).toBeTruthy();
      go("to docs");
      await waitFor(() => expect(offer()).toBeNull());
    });

    it("does not start the tour by its address", () => {
      renderApp("/docs?tour=1");
      expect(offer()).toBeNull();
      expect(screen.getByTestId("status")).toHaveTextContent("idle");
    });

    it("starts from the compass, and is not offered over the tour it started", async () => {
      renderApp("/docs");
      expect(offer()).toBeNull();
      go("launch");
      await waitFor(() => expect(screen.getByTestId("status")).not.toHaveTextContent("idle"));
      go("to query");
      expect(offer()).toBeNull();
      expect(sessionStorage.getItem(TOUR_OFFERED_KEY)).toBeNull();
    });
  });

  // A multi-tenant deployment's Platform org holds no data: the tour would show empty pages.
  describe("in the Platform org", () => {
    beforeEach(() => {
      acting.activeOrgId = "default";
    });
    afterEach(() => {
      acting.activeOrgId = "acme";
      acting.multitenancy = true;
    });

    it("does not offer the tour", () => {
      renderAt("/query");
      expect(screen.queryByText("Take the guided tour?")).toBeNull();
    });

    it("leaves the offer unclaimed for the org the person enters next", () => {
      renderAt("/query");
      expect(sessionStorage.getItem(TOUR_OFFERED_KEY)).toBeNull();
    });

    it("still starts on an explicit request", async () => {
      render(
        <TourProvider>
          <TourAutoStart demoMode={false} />
          <Compass />
        </TourProvider>,
        { initialEntries: ["/query?tour=1"] },
      );
      await waitFor(() => expect(screen.getByTestId("status")).not.toHaveTextContent("idle"));
    });

    it("offers it in the one org of a single-tenant deployment", async () => {
      acting.multitenancy = false;
      renderAt("/query");
      expect(await screen.findByText("Take the guided tour?")).toBeTruthy();
    });
  });
});
