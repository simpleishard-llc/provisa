// Copyright (c) 2026 Kenneth Stott
// Canary: 0c0b54e0-2bea-4ce0-8338-05fa819010c4
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useEffect, useState } from "react";
import { matchPath, useLocation, useSearchParams } from "react-router-dom";
import { claimTourOffer, resetTourStateForDemoSession, resolveTourOffer, useTour } from "./useTour";
import { useAuth } from "../context/AuthContext";
import { isPlatformOrg } from "../lib/platformOrg";
import { TourWelcomeModal } from "./TourWelcomeModal";

/**
 * Decides how the guided tour opens on arrival.
 *
 * `?tour=1` starts it outright and strips the param so a refresh doesn't relaunch — that URL is an
 * explicit request. Otherwise the tour is offered, not launched: a welcome modal once per browser
 * session, until it is taken or the modal's checkbox turns the offer off for good. The Platform org
 * holds no data to tour, so the offer waits there for an org that does: entering one mounts this
 * again (StorageScopeGate).
 *
 * REQ-1570: the documentation page neither offers the tour nor starts it. The offer waits there,
 * unclaimed, for the first other page.
 */
export function TourAutoStart({ demoMode }: { demoMode: boolean }) {
  const { startTour, available, running, status } = useTour();
  const { loading: authLoading, activeOrgId, multitenancy } = useAuth();
  const [searchParams, setSearchParams] = useSearchParams();
  const { pathname } = useLocation();
  const tourParam = searchParams.get("tour");
  // /login and /register are identity routes, not the product: someone arriving on an invite link
  // with a live session still lands on the sign-in form, and a tour offered over it covers the
  // thing they came to do. The offer is not spent here either — it waits for a route that has a
  // product to show.
  const identityRoute = pathname === "/login" || pathname === "/register";
  const onDocs = matchPath("/docs", pathname) !== null;
  // Decided on the first render rather than in the effect: claimTourOffer marks the session
  // offered, so it must run exactly once per mount. null: not decided yet, the page is /docs.
  const [offering, setOffering] = useState<boolean | null>(() => {
    if (
      (tourParam !== null && !onDocs) ||
      identityRoute ||
      isPlatformOrg(activeOrgId, multitenancy)
    ) {
      return false;
    }
    // Each visit to a demo server is a new visitor: drop the previous one's seen-flag, declined
    // flag and half-finished progress before deciding whether to offer, so the tour is offered
    // afresh rather than suppressed by someone else's session.
    if (demoMode) resetTourStateForDemoSession();
    return onDocs ? null : claimTourOffer();
  });
  if (offering === null) {
    // The compass started the tour from /docs, and the tour then leaves that page: there is nothing
    // left to offer, and the modal would cover the running tour.
    if (running || status !== null) setOffering(false);
    else if (!onDocs) setOffering(tourParam === null && claimTourOffer());
  }
  useEffect(() => {
    if (tourParam === null || onDocs) return;
    // The itinerary is built from the viewer's rights, and those arrive from the identity
    // bootstrap after the first render. Starting before they land asks for a tour of no steps,
    // which startTour declines — and the param is consumed by then, so nothing ever asks again.
    // `authLoading` alone does not settle this: the rights land in the roles state, and the
    // itinerary derived from them is still empty on the render that clears the loading flag, so
    // the wait runs until the itinerary itself says there is a tour to give.
    if (authLoading || !available) return;
    setSearchParams(
      (p) => {
        const n = new URLSearchParams(p);
        n.delete("tour");
        return n;
      },
      { replace: true },
    );
    // ?tour=1 always starts fresh from the top.
    startTour({ restart: true });
  }, [tourParam, onDocs, authLoading, available, startTour, setSearchParams]);
  // A viewer whose rights open none of the tour's pages is offered nothing: the modal's Start would
  // open a tour with no steps in it.
  return offering && available && !onDocs ? (
    <TourWelcomeModal
      onClose={() => {
        resolveTourOffer();
        setOffering(false);
      }}
    />
  ) : null;
}
