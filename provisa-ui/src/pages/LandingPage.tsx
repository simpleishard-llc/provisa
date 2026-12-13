// Copyright (c) 2026 Kenneth Stott
// Canary: 6b2f1e04-2a7c-4c0e-9d3a-7f1b5c8e9a42
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { InviteArrival } from "../components/InviteArrival";
import { LandingCard } from "../components/LandingCard";
import { LoginPage } from "./LoginPage";

interface LandingPageProps {
  onLoginSuccess: (token: string) => void;
  authDisabled?: boolean;
}

// Public entry page for unauthenticated visitors (REQ-1266). Rendered standalone —
// above the app shell — so a signed-out visitor lands on a branded page with the
// sign-in card, not the full Sources/Tables/Explore chrome with a bare button. The
// auth card reuses LoginPage verbatim so there is one provider-branch implementation
// (firebase → Google chooser; basic → login/register + invite flow).
export function LandingPage({ onLoginSuccess, authDisabled }: LandingPageProps) {
  return (
    <InviteArrival>
      <LandingCard>
        <LoginPage onLoginSuccess={onLoginSuccess} authDisabled={authDisabled} />
      </LandingCard>
    </InviteArrival>
  );
}
