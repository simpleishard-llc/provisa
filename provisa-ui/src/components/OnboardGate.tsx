// Copyright (c) 2026 Kenneth Stott
// Canary: 4e7c9a02-1b6d-4f38-8a55-c0d3e7b91f24
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { Suspense, useEffect, useState } from "react";
import { lazyPage } from "../pageChunks";
import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { Box, Button, Group, Stack, Text, Title } from "@mantine/core";
import { useAuth } from "../context/AuthContext";
import { fetchBootstrapStatus } from "../api/admin";
import { visitorActive } from "../lib/browserStorage";
import { isOrgSubdomainHost } from "../lib/authHost";
import { redirectToControlPlaneLogin } from "../lib/crossSubdomainAuth";
import { demoOfRefusedVisit, visitedOrg } from "../lib/sandboxOver";
import { endSession } from "../lib/session";
import { storedToken } from "../lib/sessionToken";
import { PageLoading } from "./PageLoading";
import { JoinNotice } from "./JoinNotice";
import { SandboxOverPage } from "../pages/demos/SandboxOverPage";

const OnboardOrgPage = lazyPage(() =>
  import("../pages/OnboardOrgPage").then((m) => ({ default: m.OnboardOrgPage })),
);

/**
 * REQ-1266: gates the app shell behind org membership. An authenticated user with no org
 * memberships is routed to self-service org creation; everyone else falls through to the shell.
 * Waits for the AuthProvider bootstrap (loading) so the gate keys off the settled membership set.
 */
export function OnboardGate({
  children,
  onSessionExpired,
}: {
  children: ReactNode;
  onSessionExpired: () => void;
}) {
  const { t } = useTranslation();
  const {
    orgMemberships,
    assignments,
    availableRoles,
    loading,
    authEnabled,
    userId,
    identityErrorStatus,
    refresh,
  } = useAuth();
  const token = storedToken();
  // REQ-1286: an unresolved identity has two causes that must NOT share a screen.
  //
  //   /auth/me returned 5xx (or never reached the server) -> the deployment is failing. Telling
  //   the user their account lacks access is a false statement about an access decision that was
  //   never made, and it sends them to ask an administrator for an invitation that would not help.
  //
  //   /auth/me returned 401/403 -> the credential is genuinely not accepted: expired, or an
  //   identity this deployment has not granted access to. Only THIS is an access answer.
  //
  // Presence of the token string alone is never proof of a live session; only a resolved identity
  // is (REQ-1266/REQ-1267).
  const unresolved = authEnabled && !!token && !loading && !userId;
  const serverFailed =
    unresolved &&
    identityErrorStatus !== null &&
    identityErrorStatus !== 401 &&
    identityErrorStatus !== 403;
  // REQ-1289: a credential this deployment will not accept is not a destination. The token is
  // stale — expired, or from before this deployment knew this identity — and nothing the user can
  // do on a "no access" panel changes that, so drop it and put them back on sign-in where they can
  // authenticate or create an account. The old panel stranded them and told them to ask an
  // administrator who, on a deployment whose admin slot is still unclaimed, does not exist.
  const credentialRejected = unresolved && !serverFailed;
  // REQ-1289: on an org's own address a 403 is about the org, not the credential: the account is
  // signed in and is not a member. Ending the session there sent it to sign in again, to the same
  // 403, without end. The control plane's sign-in page, where the account is known, says so and
  // offers what it can do (InviteArrival). A live demo's visitor has no login there (REQ-2006).
  const refusedByOrg =
    credentialRejected && identityErrorStatus === 403 && isOrgSubdomainHost() && !visitorActive();
  // REQ-2006: a live demo's visitor whose token is refused has a sandbox that is over, and is told
  // so: they have no account to sign in with. The visit ends when they open the demo again.
  // Its org is read as the gate mounts: AuthContext drops the stored one once /auth/me refuses it.
  const [visited] = useState(visitedOrg);
  const [overDemo, setOverDemo] = useState<string | null>(null);
  const [overError, setOverError] = useState<string | null>(null);
  useEffect(() => {
    if (!credentialRejected) return;
    if (refusedByOrg) {
      redirectToControlPlaneLogin();
      return;
    }
    if (visitorActive()) {
      let cancelled = false;
      demoOfRefusedVisit(visited)
        .then(async (demo) => {
          if (cancelled) return;
          if (demo !== null) {
            setOverDemo(demo);
            return;
          }
          // No visitor's sandbox the server knows of: the visit is none, and ends.
          await endSession();
          onSessionExpired();
        })
        .catch((e: unknown) => {
          if (!cancelled) setOverError(e instanceof Error ? e.message : String(e));
        });
      return () => {
        cancelled = true;
      };
    }
    // REQ-1326: this ends the session, so it clears what a sign-out clears. Dropping the token
    // alone left provisa_org/provisa_role and the persisted Apollo snapshot for the next identity,
    // and a live Firebase session minting the refused bearer again (endSession).
    void endSession().then(onSessionExpired);
  }, [credentialRejected, refusedByOrg, visited, onSessionExpired]);

  // REQ-1292: an unclaimed platform-admin slot outranks org onboarding. A browser that still holds
  // a valid credential would otherwise skip the sign-in page entirely — the only place the
  // first-login disclosure (REQ-1288) renders — and land on "create an organization" on a
  // deployment that has no administrator at all. Drop the credential and send them back through
  // sign-in, where they are told what claiming means before they pick a provider and claim it.
  // null = the answer is still in flight; nothing may be decided on it yet.
  // REQ-2006: a live demo's visitor holds no account to drop and claims nothing, so the slot is no
  // question of theirs. A refused visitor token still ends the visit, above.
  const slotApplies = authEnabled && !!userId && !visitorActive();
  const [slotUnclaimed, setSlotUnclaimed] = useState<boolean | null>(null);
  const [slotError, setSlotError] = useState<string | null>(null);
  useEffect(() => {
    if (!slotApplies) return;
    let cancelled = false;
    fetchBootstrapStatus()
      .then((unclaimed) => {
        if (!cancelled) setSlotUnclaimed(unclaimed);
      })
      .catch((e: unknown) => {
        if (!cancelled) setSlotError(e instanceof Error ? e.message : String(e));
      });
    return () => {
      cancelled = true;
    };
  }, [slotApplies]);
  const firstLoginPending = slotApplies && slotUnclaimed === true;
  useEffect(() => {
    if (!firstLoginPending) return;
    // REQ-1326: same as above — an unclaimed admin slot invalidates the whole session, not just
    // the credential. A stale provisa_org here rides on X-Org-Provisa into the claiming sign-in, and
    // a Firebase session left signed in keeps a bearer on every request the sign-in page makes.
    void endSession().then(onSessionExpired);
  }, [firstLoginPending, onSessionExpired]);

  if (credentialRejected && overDemo !== null) return <SandboxOverPage demo={overDemo} />;
  const retry = () => {
    setOverError(null);
    void refresh();
  };
  const unavailable = slotError ?? (credentialRejected ? overError : null);
  if (unavailable) {
    return (
      <Box maw={480} mx="auto" my={80} data-testid="identity-unavailable">
        <Stack gap="md">
          <Title order={2}>{t("onboardGate.unavailableTitle")}</Title>
          <Text c="dimmed">{unavailable}</Text>
          <Group>
            <Button data-testid="identity-unavailable-retry" onClick={retry}>
              {t("onboardGate.retry")}
            </Button>
          </Group>
        </Stack>
      </Box>
    );
  }
  if (serverFailed) {
    return (
      <Box maw={480} mx="auto" my={80} data-testid="identity-unavailable">
        <Stack gap="md">
          <Title order={2}>{t("onboardGate.unavailableTitle")}</Title>
          <Text c="dimmed">{t("onboardGate.unavailableBody")}</Text>
          <Group>
            <Button data-testid="identity-unavailable-retry" onClick={() => void refresh()}>
              {t("onboardGate.retry")}
            </Button>
          </Group>
        </Stack>
      </Box>
    );
  }
  if (unresolved) {
    // The effect above has already cleared the token and asked App to re-render the sign-in page, or
    // is leaving for the control plane;
    // render nothing rather than flashing a panel the user cannot act on.
    return null;
  }
  if (firstLoginPending) {
    // The effect above cleared the credential and asked App to re-render sign-in, where the
    // first-login disclosure lives. Render nothing rather than flashing org onboarding.
    return null;
  }
  // The shell may not be mounted on an unsettled identity. Every branch below keys off `userId`,
  // and rendering children while /auth/me is still in flight mounts the whole app only to tear it
  // down the moment the answer arrives — taking with it anything the shell had already started.
  // REQ-1472: that remount is what killed a tour launched by ?tour=1; its provider was unmounted
  // mid-step and the query param that would have restarted it was already consumed.
  if (authEnabled && loading) {
    return (
      <div className="page">
        <PageLoading />
      </div>
    );
  }
  if (slotApplies && slotUnclaimed === null) {
    // The admin-slot answer decides which screen this is; do not guess it.
    return (
      <div className="page">
        <PageLoading />
      </div>
    );
  }
  // REQ-1337: a control-plane principal (one holding the `cross_org` RIGHT) may hold zero org
  // memberships by design — the onboarding flow is for tenant users who must join or create an org.
  // The assigned role ids from /auth/me are resolved to the rights those roles carry; no role name
  // is tested here.
  const assignedRoleIds = new Set(assignments.map((a) => a.role_id));
  const canActCrossOrg = availableRoles.some(
    (r) => assignedRoleIds.has(r.id) && r.effectiveCapabilities.includes("cross_org"),
  );
  if (
    authEnabled &&
    token &&
    !loading &&
    userId &&
    orgMemberships.length === 0 &&
    !canActCrossOrg
  ) {
    return (
      <Suspense
        fallback={
          <div className="page">
            <PageLoading />
          </div>
        }
      >
        <OnboardOrgPage />
      </Suspense>
    );
  }
  // REQ-1478: a membership the user did not create is explained here, above the shell, on the first
  // sign-in after it was granted.
  return (
    <>
      <JoinNotice />
      {children}
    </>
  );
}
