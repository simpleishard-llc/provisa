// Copyright (c) 2026 Kenneth Stott
// Canary: 82d53ce7-7898-48e0-886c-f71562244b4c
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import { Alert, Button, Group, Loader, Stack, Text, Title } from "@mantine/core";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router-dom";
import { InviteRefusedError, fetchBootstrapStatus, redeemInvite } from "../api/admin";
import { useAuth } from "../context/AuthContext";
import { isOrgSubdomainHost, orgFromHost, orgOrigin } from "../lib/authHost";
import { visitorActive } from "../lib/browserStorage";
import { nextParam, returnTo } from "../lib/crossSubdomainAuth";
import { forgetInvite, inviteInAddress, pendingInvite } from "../lib/pendingInvite";
import { endSession } from "../lib/session";
import { storedToken } from "../lib/sessionToken";
import { LandingCard } from "./LandingCard";
import { PageLoading } from "./PageLoading";

/** The org a return address names, or null: the address is not an org's. */
function orgOf(next: string | null): string | null {
  if (next === null) return null;
  const { hostname } = new URL(next);
  return isOrgSubdomainHost(hostname) ? orgFromHost(hostname) : null;
}

/**
 * REQ-1616, REQ-1289: someone already signed in who arrives on the sign-in page.
 *
 * An org's address sends two kinds of visitor here who have nothing to sign in to: one following an
 * invitation, redeemed for the account they are signed in with, and one whose account the org
 * refused as not a member, told so here. Everyone else gets the sign-in page. Signed in means the
 * server resolved the identity (OnboardGate): a stored token it refuses is a sign-in like any other.
 */
export function InviteArrival({ children }: { children: ReactNode }) {
  const { loading, userId } = useAuth();
  if (isOrgSubdomainHost() || visitorActive() || !storedToken()) {
    return <>{children}</>;
  }
  if (loading) return <PageLoading />;
  if (!userId) return <>{children}</>;
  return <SignedInArrival account={userId}>{children}</SignedInArrival>;
}

/** What the arrival came to: the sign-in page after all, or the notice, with what went wrong. */
type Outcome = { signIn: true } | { signIn: false; problem: string | null; retry: boolean };

function SignedInArrival({ account, children }: { account: string; children: ReactNode }) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { email, orgMemberships, selectOrg } = useAuth();
  // Read once: the invitation leaves the address and the storage when it is settled.
  const [invite] = useState(() => inviteInAddress() ?? pendingInvite());
  const [next] = useState(() => nextParam());
  const org = orgOf(next);
  const member = org !== null && orgMemberships.some((m) => m.org_id === org);
  const arriving = invite !== null || (org !== null && !member);
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const started = useRef(false);

  const enter = async (joined: string) => {
    const address = next ?? orgOrigin(joined);
    if (address) {
      returnTo(address);
      return;
    }
    await selectOrg(joined);
    navigate("/", { replace: true });
  };

  // Answers null when the visitor is leaving for the org.
  const settle = async (): Promise<Outcome | null> => {
    try {
      // REQ-1292: while nobody administers the deployment, sign-in is where that is said.
      if (await fetchBootstrapStatus()) return { signIn: true };
      if (invite === null) return { signIn: false, problem: null, retry: false };
      const { org_id } = await redeemInvite(invite);
      forgetInvite();
      await enter(org_id);
      return null;
    } catch (err) {
      if (!(err instanceof InviteRefusedError)) {
        const problem = err instanceof Error ? err.message : String(err);
        return { signIn: false, problem, retry: true };
      }
      forgetInvite();
      // A member following a spent link is where the link leads already.
      if (org !== null && member) {
        await enter(org);
        return null;
      }
      const problem = err.selfIssued ? err.message : t("inviteArrival.noLongerValid");
      return { signIn: false, problem, retry: false };
    }
  };

  useEffect(() => {
    // Once per arrival: a render while the request is in flight must not redeem it twice.
    if (!arriving || started.current) return;
    started.current = true;
    void settle().then(setOutcome);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once per arrival, whatever re-renders
  }, [arriving]);

  if (!arriving || outcome?.signIn) return <>{children}</>;

  if (outcome === null) {
    return (
      <LandingCard>
        <Stack align="center" gap="sm" data-testid="arrival-working">
          <Loader size="sm" />
          {invite !== null && (
            <Text ta="center">
              {org === "sandbox" ? t("loginPage.sandboxBuildingBody") : t("inviteArrival.joining")}
            </Text>
          )}
        </Stack>
      </LandingCard>
    );
  }

  const switchAccount = async () => {
    await endSession();
    // The same address, signed out: the next account is returned to the org, invitation in hand.
    returnTo(window.location.href);
  };

  return (
    <LandingCard>
      <Stack gap="sm">
        <Title order={2}>
          {org !== null && !member
            ? t("inviteArrival.notMemberTitle", { org })
            : t("inviteArrival.notJoinedTitle")}
        </Title>
        {outcome.problem !== null && (
          <Alert color="red" data-testid="arrival-notice">
            {outcome.problem}
          </Alert>
        )}
        <Text data-testid="arrival-account">
          {t("inviteArrival.signedInAs", { account: email ?? account })}
        </Text>
        {org !== null && !member && <Text>{t("inviteArrival.notMemberBody", { org })}</Text>}
        <Group gap="sm">
          {outcome.retry && (
            <Button data-testid="arrival-retry" onClick={() => returnTo(window.location.href)}>
              {t("onboardGate.retry")}
            </Button>
          )}
          {orgMemberships.length > 0 && (
            <Button
              variant={outcome.retry ? "default" : "filled"}
              data-testid="arrival-own-org"
              onClick={() => navigate("/", { replace: true })}
            >
              {t("inviteArrival.ownOrg")}
            </Button>
          )}
          <Button
            variant="default"
            data-testid="arrival-other-account"
            onClick={() => void switchAccount()}
          >
            {t("inviteArrival.otherAccount")}
          </Button>
        </Group>
      </Stack>
    </LandingCard>
  );
}
