// Copyright (c) 2026 Kenneth Stott
// Canary: ce0e4d9c-dae1-40a1-a524-77b59b7c7bec
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useState, useEffect } from "react";
import type { FormEvent } from "react";
import { useNavigate } from "react-router-dom";
import {
  Alert,
  Button,
  Collapse,
  Divider,
  Group,
  Loader,
  PasswordInput,
  Stack,
  Text,
  TextInput,
  Title,
} from "@mantine/core";
import { useTranslation } from "react-i18next";
import { FormField, FormFooter, FormLayout } from "../components/form/FormLayout";
import {
  fetchProviderType,
  fetchBootstrapStatus,
  claimBootstrap,
  registerAccount,
  fetchInviteInfo,
  redeemInvite,
  InviteRefusedError,
} from "../api/admin";
import type { InviteInfo } from "../api/admin";
import { CLAIMED_ADMIN_FLAG } from "../components/PlatformAdminWelcomeModal";
import { serverMessage, requestFailed } from "../i18n/serverMessage";
import { SessionStorageError } from "../lib/browserStorage";
import { startSession, startSuperuserSession } from "../lib/session";
import { forgetInvite, pendingInvite, rememberInvite } from "../lib/pendingInvite";
import { storedToken } from "../lib/sessionToken";
import { notifySuccess } from "../lib/notifySuccess";
import { isOrgSubdomainHost } from "../lib/authHost";
import { nextParam, redirectToControlPlaneLogin, returnTo } from "../lib/crossSubdomainAuth";
import { fetchPublicBranding } from "../api/branding";
import type { PublicBranding } from "../api/branding";
import { applyOrgBranding, brandingOrg } from "../lib/orgBranding";
import { OrgBrandingHeader } from "../components/OrgBrandingHeader";
import { setStored } from "../lib/browserStorage";
import { PASSWORD_CHANGE_REQUIRED } from "../api/breakglass";
import { BreakglassPasswordForm } from "../components/BreakglassPasswordForm";

const API_BASE = import.meta.env.VITE_API_BASE || "";

interface LoginPageProps {
  onLoginSuccess: (token: string) => void;
  authDisabled?: boolean;
}

export function LoginPage({ onLoginSuccess, authDisabled }: LoginPageProps) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const [provider, setProvider] = useState<string | null>(null);
  const [providerLoading, setProviderLoading] = useState(true);
  // REQ-1288: the first identity to authenticate silently becomes the platform admin. Say so
  // before any provider is picked, so signing in is a decision rather than a surprise.
  const [firstLogin, setFirstLogin] = useState(false);

  const [mode, setMode] = useState<"login" | "register">(() =>
    new URLSearchParams(window.location.search).get("invite") ? "register" : "login",
  );
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [regEmail, setRegEmail] = useState("");
  const [regDisplayName, setRegDisplayName] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  // REQ-1602: create_environment (reserve + provision + copy_model) runs synchronously inside
  // redeemInvite and can take several seconds — distinct from the generic "signing in" state so a
  // sandbox visitor sees what is actually happening instead of a stalled-looking button.
  const [provisioning, setProvisioning] = useState(false);
  const [inviteInfo, setInviteInfo] = useState<InviteInfo | null>(null);
  // Why the invitation in the address cannot be used: the server refused it, or did not answer.
  const [inviteError, setInviteError] = useState<Error | null>(null);
  // REQ-1472: the deployment's break-glass account. It is not an IdP account, so under a
  // provider like firebase there is no button that can sign it in — this reveals its own form.
  // The email form is the tallest part of the sign-in card and most visitors use an SSO button, so
  // it stays collapsed behind a disclosure until asked for -- the card opens at roughly half height.
  const [emailOpen, setEmailOpen] = useState(false);
  const [operatorMode, setOperatorMode] = useState(false);
  // REQ-1264: the break-glass sign-in was refused until its generated password is replaced.
  const [passwordChange, setPasswordChange] = useState(false);
  // REQ-1264: the password was changed on a deployment that cannot issue the session itself.
  // REQ-1486: the branding of the org this sign-in is for. Null until it is read, and null forever
  // on a sign-in that belongs to no org — the header renders nothing in both cases.
  const [branding, setBranding] = useState<PublicBranding | null>(null);

  // REQ-1348: no sign-in form is reachable on an org subdomain — the identity provider only
  // authorizes the control-plane host, so rendering one here offers a button that cannot work.
  // Reached after a sign-out, or by navigating to /login directly.
  useEffect(() => {
    if (!isOrgSubdomainHost()) return;
    // A session that survived (the subdomain relay already borrowed a bearer) means this page was
    // reached with nothing to sign in to; go back to the app rather than out to the control plane.
    if (storedToken()) navigate("/", { replace: true });
    else redirectToControlPlaneLogin();
  }, [navigate]);

  // REQ-1265: the SAML service provider sends the browser back here with the session token, or
  // the reason it refused, in the URL fragment (never sent to a server). Taken once, then removed
  // from the address bar so the token is not left in history.
  const [samlFragment] = useState(() => new URLSearchParams(window.location.hash.slice(1)));
  const samlRefused = provider === "saml" && samlFragment.get("saml_error") !== null;
  useEffect(() => {
    if (provider !== "saml") return;
    const token = samlFragment.get("saml_token");
    if (!token && samlFragment.get("saml_error") === null) return;
    window.history.replaceState(null, "", window.location.pathname + window.location.search);
    if (!token) return;
    try {
      startSession(token);
    } catch (e) {
      if (!(e instanceof SessionStorageError)) throw e;
      return; // logged and noticed where it failed: the sign-in page stays
    }
    onLoginSuccess(token);
    // REQ-1616: an invitation still held is redeemed for the session just begun (InviteArrival).
    if (pendingInvite()) return;
    const next = nextParam();
    if (next) returnTo(next);
    else navigate("/", { replace: true });
  }, [provider, samlFragment, navigate, onLoginSuccess]);

  useEffect(() => {
    fetchProviderType()
      .then(setProvider)
      .catch(() => setProvider(null))
      .finally(() => setProviderLoading(false));

    // Kept independent of the provider fetch: a failure here must not decide which sign-in UI
    // renders. The banner is an added warning, so its absence degrades to today's behavior.
    fetchBootstrapStatus()
      .then(setFirstLogin)
      .catch(() => setFirstLogin(false));

    // REQ-1486: the org's own mark, when this sign-in belongs to an org. A failure here is
    // reported to the console and leaves the page unbranded rather than blocking sign-in — the
    // branding is a presentation layer over a form that must work regardless.
    const org = brandingOrg();
    if (org) {
      fetchPublicBranding(org)
        .then((read) => {
          setBranding(read);
          applyOrgBranding(read.branding);
        })
        .catch((err: unknown) => console.error("org branding could not be read:", err));
    }

    const params = new URLSearchParams(window.location.search);
    const token = params.get("invite");
    if (token) {
      // REQ-1616: write it down before anything can navigate. From here the token has to survive a
      // provider round trip to be redeemable at all, and the address bar is not where it survives.
      rememberInvite(token);
      console.log("[LoginPage] fetching invite info for:", token);
      fetchInviteInfo(token)
        .then((info) => {
          console.log("[LoginPage] invite fetched:", info);
          setInviteInfo(info);
        })
        .catch((err) => {
          console.error("[LoginPage] invite fetch failed:", err);
          setInviteError(err);
          if (!(err instanceof InviteRefusedError)) return;
          // REQ-1616: refused the same way on every retry, so it is dropped here and the sign-in
          // below goes ahead with nothing to redeem.
          forgetInvite();
          setMode("login");
        });
    }
  }, []);

  if (authDisabled) {
    return (
      <div className="page">
        <Title order={2}>{t("loginPage.loginTitle")}</Title>
        <Text>{t("loginPage.authNotConfigured")}</Text>
      </div>
    );
  }

  if (providerLoading) {
    return (
      <div className="page">
        <Text>{t("loginPage.loading")}</Text>
      </div>
    );
  }

  // REQ-1294: claiming happens behind a provider redirect, and the app shell that must disclose it
  // is a different render tree than this page. Record the claim so the shell can state, once, what
  // this sign-in just made the user. Only a true response sets it — a claim the server refused
  // (the slot was already taken) must not produce a "you are now the administrator" modal.
  //
  // A first-login claim carries no invitation. The slot is unclaimed only on a deployment that has
  // no administrator yet, so nobody there can have issued one: an invitation still held in this
  // browser is left over from before the deployment was reset (its invites deleted with
  // everything else), and redeeming it would refuse the sign-in that is taking the slot.
  const claimAndRecord = async () => {
    forgetInvite();
    if (await claimBootstrap()) {
      setStored(CLAIMED_ADMIN_FLAG, "1", { global: true });
    }
  };

  // REQ-1616: redeem the invitation this browser is holding, if any. Answers whether sign-in may
  // finish. An invitation the server refuses (unknown, spent or expired) is refused identically on
  // every retry, so it is dropped and the visitor told the link is no longer valid: the next
  // attempt then signs in with nothing held. Any other failure keeps it held and propagates.
  const redeemHeldInvite = async (): Promise<boolean> => {
    const inviteToken = pendingInvite();
    if (!inviteToken) return true;
    setProvisioning(true);
    try {
      await redeemInvite(inviteToken);
      forgetInvite();
      return true;
    } catch (err) {
      if (!(err instanceof InviteRefusedError)) throw err;
      forgetInvite();
      // The account exists now, so the next attempt signs in to it rather than creating it again.
      setMode("login");
      setError(err.selfIssued ? err.message : t("loginPage.inviteNoLongerValid"));
      return false;
    } finally {
      setProvisioning(false);
    }
  };

  // Leave /login now that a token exists, or the /login route keeps rendering this page.
  //
  // REQ-1348: an org subdomain that cannot sign in sends the user here with `?next=` and expects
  // them back. `nextParam` validates the target against this deployment's own hosts, so a crafted
  // link cannot forward a freshly-minted session off-site. The return is a full navigation rather
  // than a route change because it crosses origins; the subdomain then borrows this session
  // through the auth relay.
  const finishLogin = (token: string) => {
    onLoginSuccess(token);
    const next = nextParam();
    if (next) returnTo(next);
    else navigate("/", { replace: true });
  };

  const handleBasicLogin = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setLoading(true);
    let token: string | null = null;
    try {
      const resp = await fetch(`${API_BASE}/auth/login`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username, password }),
      });
      if (!resp.ok) {
        const body = await resp.json().catch(() => ({ detail: resp.statusText }));
        setError(serverMessage(body, requestFailed("Login", resp.status)));
        return;
      }
      const data = await resp.json();
      // REQ-1326: a sign-in starts a session, so the previous one's org/role/cache go first.
      startSession(data.access_token);
      // REQ-1290: same explicit claim as the Firebase paths — the server never claims the
      // platform-admin slot on its own, so signing in from the first-login page is what takes it.
      if (firstLogin) {
        await claimAndRecord();
      }
      // REQ-1616: an existing account has no /register step to redeem it in.
      if (!(await redeemHeldInvite())) return;
      token = data.access_token;
    } catch (e) {
      // The server did not answer (it is down, or the network is).
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
    if (token) finishLogin(token);
  };

  // REQ-1472: the break-glass exchange. Mounted for every provider, so this form works on a
  // deployment whose users sign in through an IdP.
  const handleOperatorLogin = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setLoading(true);
    let token: string | null = null;
    try {
      const resp = await fetch(`${API_BASE}/auth/superuser-login`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username, password }),
      });
      if (!resp.ok) {
        const body = await resp.json().catch(() => ({ detail: resp.statusText }));
        // REQ-1264: the first sign-in with the generated password is refused until it is changed.
        if (resp.status === 403 && body.code === PASSWORD_CHANGE_REQUIRED) {
          setPasswordChange(true);
          return;
        }
        setError(serverMessage(body, requestFailed("Login", resp.status)));
        return;
      }
      const data = await resp.json();
      // REQ-1326: a sign-in starts a session, so the previous one's org/role/cache go first.
      // REQ-1472: under the operator key — see lib/sessionToken for why it is not `provisa_token`.
      startSuperuserSession(data.access_token);
      token = data.access_token;
    } catch (e) {
      // The server did not answer (it is down, or the network is).
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
    if (token) finishLogin(token);
  };

  const handleRegister = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    if (password !== confirmPassword) {
      setError(t("loginPage.passwordsDoNotMatch"));
      return;
    }
    setLoading(true);
    try {
      await registerAccount({
        username,
        password,
        email: regEmail || undefined,
        display_name: regDisplayName || undefined,
        invite_token: inviteInfo?.token,
      });
      // REQ-1616: /register redeemed it server-side, so nothing is owed a redemption any more.
      if (inviteInfo) forgetInvite();
      setMode("login");
      setPassword("");
      setConfirmPassword("");
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("loginPage.registrationFailed"));
    } finally {
      setLoading(false);
    }
  };

  const handleFirebaseLogin = async (idp: "google" | "github" | "microsoft") => {
    setError(null);
    setLoading(true);
    try {
      const firebase = await import("../lib/firebase");
      const idToken =
        idp === "github"
          ? await firebase.signInWithGithub()
          : idp === "microsoft"
            ? await firebase.signInWithMicrosoft()
            : await firebase.signInWithGoogle();
      // REQ-1326: a sign-in starts a session, so the previous one's org/role/cache go first.
      startSession(idToken);
      // REQ-1290: this click IS the consent the first-login notice asked for, so claim the
      // platform-admin slot here. The server never claims it on its own, which is why a refresh
      // with a still-valid token can no longer take it before this page has been seen.
      if (firstLogin) {
        await claimAndRecord();
      }
      // A bearer identity has no /register step, so an ?invite= link is redeemed here — after the
      // token is stored (authFetch attaches it) and before navigating — to add org membership + the
      // invite's role. This is how a GitHub-authed user becomes the first admin of an invited org.
      //
      // REQ-1616: read from the remembered token rather than from this tab's query string. The two
      // are the same on the ordinary path; they differ exactly where the query was lost, and there
      // the query says "no invitation" about a visitor who is holding one.
      if (!(await redeemHeldInvite())) return;
      finishLogin(idToken);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("loginPage.firebaseSignInFailed"));
    } finally {
      setLoading(false);
    }
  };

  const handleFirebaseEmail = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    if (mode === "register" && password !== confirmPassword) {
      setError(t("loginPage.passwordsDoNotMatch"));
      return;
    }
    setLoading(true);
    try {
      const firebase = await import("../lib/firebase");
      const idToken =
        mode === "register"
          ? await firebase.registerWithEmailPassword(regEmail, password)
          : await firebase.signInWithEmailPassword(regEmail, password);
      // REQ-1326: a sign-in starts a session, so the previous one's org/role/cache go first.
      startSession(idToken);
      // REQ-1290: same explicit claim as the provider buttons — submitting this form on the
      // first-login page is the deliberate act that takes the platform-admin slot.
      if (firstLogin) {
        await claimAndRecord();
      }
      // REQ-1616: the remembered token, for the same reason as the provider path above.
      if (!(await redeemHeldInvite())) return;
      finishLogin(idToken);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("loginPage.firebaseSignInFailed"));
    } finally {
      setLoading(false);
    }
  };

  const firstLoginNotice = firstLogin ? (
    <Alert
      color="blue"
      mb="md"
      title={t("loginPage.firstLoginTitle")}
      data-testid="first-login-notice"
    >
      {t("loginPage.firstLoginBody")}
    </Alert>
  ) : null;

  // Above the sign-in on every provider's page: an invitation link that cannot be used says why.
  const inviteRefused = inviteError instanceof InviteRefusedError;
  const inviteNotice = inviteError && (
    <Alert
      color="red"
      mb="md"
      title={inviteRefused ? inviteError.message : undefined}
      data-testid="invite-error"
    >
      {inviteRefused ? t("loginPage.inviteAskForNew") : inviteError.message}
    </Alert>
  );

  // REQ-1472: the operator form, reachable from any provider's sign-in page. Rendered as its own
  // view rather than inline so the IdP buttons above it cannot be mistaken for the credential
  // this form takes — the break-glass account exists only in this deployment's own config.
  // REQ-1264: the forced first-sign-in rotation, in place of the refused operator sign-in.
  if (operatorMode && passwordChange) {
    return (
      <div className="page">
        <OrgBrandingHeader branding={branding} />
        <Title order={2}>{t("breakglassPassword.title")}</Title>
        <BreakglassPasswordForm
          username={username}
          currentPassword={password}
          onChanged={(token) => {
            setPasswordChange(false);
            setPassword("");
            if (token === null) {
              notifySuccess(t("breakglassPassword.changedSignIn"));
              return;
            }
            // REQ-1472: the new session is an operator session, under the operator key.
            try {
              startSuperuserSession(token);
            } catch (e) {
              if (!(e instanceof SessionStorageError)) throw e;
              return; // logged and noticed where it failed: the sign-in page stays
            }
            finishLogin(token);
          }}
          onCancel={() => {
            setPasswordChange(false);
            setPassword("");
          }}
        />
      </div>
    );
  }

  if (operatorMode) {
    return (
      <div className="page">
        <OrgBrandingHeader branding={branding} />
        <Title order={2}>{t("loginPage.operatorSignInTitle")}</Title>
        <form onSubmit={handleOperatorLogin} style={{ maxWidth: 360 }}>
          <FormLayout>
            <FormField size="long">
              <TextInput
                label={t("loginPage.username")}
                value={username}
                onChange={(e) => setUsername(e.currentTarget.value)}
                required
                withAsterisk={false}
                autoComplete="username"
                data-testid="operator-username-input"
              />
            </FormField>
            <FormField size="long">
              <PasswordInput
                label={t("loginPage.password")}
                value={password}
                onChange={(e) => setPassword(e.currentTarget.value)}
                required
                withAsterisk={false}
                autoComplete="current-password"
                data-testid="operator-password-input"
              />
            </FormField>
            {error && (
              <Alert color="red" data-testid="login-error">
                {error}
              </Alert>
            )}
            {/* The card's action first, then its other one, in the shared footer. */}
            <FormFooter
              action={
                <Button
                  type="submit"
                  disabled={loading}
                  loading={loading}
                  data-testid="operator-login-button"
                >
                  {loading ? t("loginPage.signingIn") : t("loginPage.operatorSignIn")}
                </Button>
              }
            >
              <Button
                type="button"
                variant="default"
                onClick={() => {
                  setOperatorMode(false);
                  setError(null);
                }}
                disabled={loading}
                data-testid="operator-back-button"
              >
                {t("loginPage.backToSignIn")}
              </Button>
            </FormFooter>
          </FormLayout>
        </form>
      </div>
    );
  }

  const isSandbox = inviteInfo?.org_id === "sandbox";
  const sandboxBanner = isSandbox ? (
    provisioning ? (
      <Alert
        color="violet"
        mb="md"
        title={t("loginPage.sandboxBuildingTitle")}
        icon={<Loader color="violet" size="sm" data-testid="sandbox-provisioning-spinner" />}
        data-testid="sandbox-provisioning-notice"
      >
        {t("loginPage.sandboxBuildingBody")}
      </Alert>
    ) : (
      <Alert
        color="violet"
        mb="md"
        title={t("loginPage.sandboxTryTitle")}
        icon={<Text size="xl">✨</Text>}
        data-testid="sandbox-notice"
      >
        {t("loginPage.sandboxTryBody")}
      </Alert>
    )
  ) : null;

  // REQ-1265: SAML signs in at the identity provider; this page only starts the round trip.
  if (provider === "saml") {
    return (
      <div className="page">
        <OrgBrandingHeader branding={branding} />
        <Title order={2}>{t("loginPage.signInTitle")}</Title>
        {inviteNotice}
        {samlRefused && (
          <Alert color="red" mb="md" data-testid="login-error">
            {t("loginPage.samlSignInFailed")}
          </Alert>
        )}
        <Stack gap="sm" style={{ maxWidth: 320 }}>
          <Button
            component="a"
            href={`${API_BASE}/auth/saml/login`}
            data-testid="saml-signin-button"
          >
            {t("loginPage.signInWithSso")}
          </Button>
          {/* A secondary action: its natural width, at the start of the line. */}
          <Group justify="flex-start">
            <Button
              variant="subtle"
              data-testid="operator-signin-toggle"
              onClick={() => {
                setError(null);
                setOperatorMode(true);
              }}
            >
              {t("loginPage.operatorSignIn")}
            </Button>
          </Group>
        </Stack>
      </div>
    );
  }

  if (provider === "firebase") {
    return (
      <div className="page">
        <OrgBrandingHeader branding={branding} />
        <Title order={2}>
          {isSandbox
            ? t("loginPage.sandboxHeading")
            : firstLogin
              ? t("loginPage.firstLoginHeading")
              : t("loginPage.signInTitle")}
        </Title>
        {sandboxBanner}
        {inviteNotice}
        {firstLoginNotice}
        {error && (
          <Alert color="red" mb="md" data-testid="login-error">
            {error}
          </Alert>
        )}
        <Stack gap="sm" style={{ maxWidth: 320 }}>
          <Button
            data-changes="true"
            data-testid="firebase-signin-button"
            onClick={() => handleFirebaseLogin("google")}
            disabled={loading}
            loading={loading}
          >
            {loading ? t("loginPage.signingIn") : t("loginPage.signInWithGoogle")}
          </Button>
          <Button
            data-changes="true"
            variant="default"
            data-testid="firebase-signin-github-button"
            onClick={() => handleFirebaseLogin("github")}
            disabled={loading}
            loading={loading}
          >
            {loading ? t("loginPage.signingIn") : t("loginPage.signInWithGithub")}
          </Button>
          <Button
            data-changes="true"
            variant="default"
            data-testid="firebase-signin-microsoft-button"
            onClick={() => handleFirebaseLogin("microsoft")}
            disabled={loading}
            loading={loading}
          >
            {loading ? t("loginPage.signingIn") : t("loginPage.signInWithMicrosoft")}
          </Button>
          <Divider label={t("loginPage.orDivider")} labelPosition="center" />
          {!emailOpen && (
            <Button
              variant="default"
              data-testid="firebase-email-disclosure"
              onClick={() => {
                setError(null);
                setEmailOpen(true);
              }}
              disabled={loading}
            >
              {t("loginPage.continueWithEmail")}
            </Button>
          )}
          <Collapse in={emailOpen}>
            <form onSubmit={handleFirebaseEmail}>
              <FormLayout>
                <FormField size="long">
                  <TextInput
                    type="email"
                    label={t("loginPage.email")}
                    data-testid="firebase-email-input"
                    value={regEmail}
                    onChange={(e) => setRegEmail(e.currentTarget.value)}
                    required
                  />
                </FormField>
                <FormField size="long">
                  <PasswordInput
                    label={t("loginPage.password")}
                    data-testid="firebase-password-input"
                    value={password}
                    onChange={(e) => setPassword(e.currentTarget.value)}
                    required
                  />
                </FormField>
                {mode === "register" && (
                  <FormField size="long">
                    <PasswordInput
                      label={t("loginPage.confirmPassword")}
                      data-testid="firebase-confirm-password-input"
                      value={confirmPassword}
                      onChange={(e) => setConfirmPassword(e.currentTarget.value)}
                      required
                    />
                  </FormField>
                )}
                <Button
                  type="submit"
                  data-testid="firebase-email-submit"
                  disabled={loading}
                  loading={loading}
                >
                  {loading
                    ? t("loginPage.signingIn")
                    : mode === "register"
                      ? t("loginPage.createAccount")
                      : t("loginPage.signInWithEmail")}
                </Button>
                {/* A secondary action: its natural width, at the start of the line. */}
                <Group justify="flex-start">
                  <Button
                    variant="subtle"
                    size="compact-sm"
                    data-testid="firebase-email-toggle"
                    onClick={() => {
                      setError(null);
                      setMode(mode === "register" ? "login" : "register");
                    }}
                    disabled={loading}
                  >
                    {mode === "register"
                      ? t("loginPage.haveAccountSignIn")
                      : t("loginPage.needAccountRegister")}
                  </Button>
                </Group>
              </FormLayout>
            </form>
          </Collapse>
          {/* A secondary action: its natural width, at the start of the line. */}
          <Group justify="flex-start">
            <Button
              variant="subtle"
              size="compact-sm"
              data-testid="operator-signin-toggle"
              onClick={() => {
                setError(null);
                setOperatorMode(true);
              }}
              disabled={loading}
            >
              {t("loginPage.operatorSignIn")}
            </Button>
          </Group>
        </Stack>
      </div>
    );
  }

  if (mode === "register" && provider === "basic") {
    return (
      <div className="page">
        <OrgBrandingHeader branding={branding} />
        <Title order={2}>{t("loginPage.createAccountTitle")}</Title>
        {inviteNotice}
        <form onSubmit={handleRegister} style={{ maxWidth: 360 }}>
          <FormLayout>
            <FormField size="long">
              <TextInput
                id="reg-username"
                label={t("loginPage.username")}
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                required
                withAsterisk={false}
                autoComplete="username"
                data-testid="reg-username-input"
              />
            </FormField>
            <FormField size="long">
              <TextInput
                id="reg-email"
                type="email"
                label={t("loginPage.email")}
                value={regEmail}
                onChange={(e) => setRegEmail(e.target.value)}
                autoComplete="email"
                data-testid="reg-email-input"
              />
            </FormField>
            <FormField size="long">
              <TextInput
                id="reg-displayname"
                label={t("loginPage.displayName")}
                value={regDisplayName}
                onChange={(e) => setRegDisplayName(e.target.value)}
                data-testid="reg-displayname-input"
              />
            </FormField>
            {inviteInfo && (
              <FormField size="long">
                <TextInput
                  label={t("loginPage.organization")}
                  value={inviteInfo.org_name}
                  readOnly
                  data-testid="reg-org-input"
                />
              </FormField>
            )}
            <FormField size="long">
              <PasswordInput
                id="reg-password"
                label={t("loginPage.password")}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                required
                withAsterisk={false}
                autoComplete="new-password"
                data-testid="reg-password-input"
              />
            </FormField>
            <FormField size="long">
              <PasswordInput
                id="reg-confirm"
                label={t("loginPage.confirmPassword")}
                value={confirmPassword}
                onChange={(e) => setConfirmPassword(e.target.value)}
                required
                withAsterisk={false}
                autoComplete="new-password"
                data-testid="reg-confirm-input"
              />
            </FormField>
            {error && (
              <Alert color="red" data-testid="register-error">
                {error}
              </Alert>
            )}
            {/* The card's action first, then its other one, in the shared footer. */}
            <FormFooter
              action={
                <Button
                  type="submit"
                  disabled={loading}
                  loading={loading}
                  data-testid="create-account-button"
                >
                  {loading ? t("loginPage.creating") : t("loginPage.createAccount")}
                </Button>
              }
            >
              <Button
                type="button"
                variant="default"
                onClick={() => {
                  setMode("login");
                  setError(null);
                }}
                disabled={loading}
                data-testid="back-to-login-button"
              >
                {t("loginPage.backToLogin")}
              </Button>
            </FormFooter>
          </FormLayout>
        </form>
      </div>
    );
  }

  return (
    <div className="page">
      <OrgBrandingHeader branding={branding} />
      <Title order={2}>
        {firstLogin ? t("loginPage.firstLoginHeading") : t("loginPage.loginTitle")}
      </Title>
      {inviteNotice}
      {firstLoginNotice}
      <form onSubmit={handleBasicLogin} style={{ maxWidth: 360 }}>
        <FormLayout>
          <FormField size="long">
            <TextInput
              id="username"
              label={t("loginPage.username")}
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              required
              withAsterisk={false}
              autoComplete="username"
              data-testid="username-input"
            />
          </FormField>
          <FormField size="long">
            <PasswordInput
              id="password"
              label={t("loginPage.password")}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              required
              withAsterisk={false}
              autoComplete="current-password"
              data-testid="password-input"
            />
          </FormField>
          {error && (
            <Alert color="red" data-testid="login-error">
              {error}
            </Alert>
          )}
          {/* The card's action first, then its other one, in the shared footer. */}
          <FormFooter
            action={
              <Button type="submit" disabled={loading} loading={loading} data-testid="login-button">
                {loading ? t("loginPage.loggingIn") : t("loginPage.loginTitle")}
              </Button>
            }
          >
            {provider === "basic" && (
              <Button
                type="button"
                variant="default"
                onClick={() => {
                  setMode("register");
                  setError(null);
                }}
                disabled={loading}
                data-testid="create-account-link-button"
              >
                {t("loginPage.createAccount")}
              </Button>
            )}
          </FormFooter>
        </FormLayout>
      </form>
    </div>
  );
}
