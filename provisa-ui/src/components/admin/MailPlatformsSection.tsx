// Copyright (c) 2026 Kenneth Stott
// Canary: 9338abaa-919a-4722-840e-a09ff09ef505
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1923: the mail platforms the organisation's sources connect to. For each platform an
// administrator enters the client the organisation registered with it, once; the address to
// register there is shown ready to copy. Nobody adding a source sees any of this.
//
// A credential field keeps what was typed -- the value, or a reference to a secret the
// administrator created -- and shows it again, behind the reveal control.

import { useCallback, useEffect, useState } from "react";
import {
  Alert,
  Badge,
  Button,
  Card,
  Checkbox,
  CopyButton,
  Group,
  PasswordInput,
  Stack,
  Text,
  TextInput,
  Textarea,
  Title,
} from "@mantine/core";
import { useTranslation } from "react-i18next";
import {
  deleteMailPlatform,
  fetchMailPlatforms,
  putMailPlatform,
  type MailPlatforms,
} from "../../api/mailPlatforms";
import { useAuth } from "../../context/AuthContext";
import { notifySuccess } from "../../lib/notifySuccess";
import { draftOf, needsClient, platformMissing, type Draft } from "./mailPlatformDraft";
import { FieldGroup, FormChecks, FormField, FormFooter, FormLayout } from "../form/FormLayout";

export function MailPlatformsSection() {
  const { t, i18n } = useTranslation();
  const { activeOrgId } = useAuth();
  const [state, setState] = useState<MailPlatforms | null>(null);
  const [drafts, setDrafts] = useState<Record<string, Draft>>({});
  const [busy, setBusy] = useState("");
  // A failed save or removal stays in place under its platform: the server's words are what the reader acts on.
  const [failure, setFailure] = useState<{ platform: string; text: string } | null>(null);
  const [error, setError] = useState("");

  const load = useCallback(() => {
    if (!activeOrgId) return;
    fetchMailPlatforms(activeOrgId)
      .then((answered) => {
        setState(answered);
        setDrafts(Object.fromEntries(answered.platforms.map((p) => [p.platform, draftOf(p)])));
      })
      .catch((e: unknown) => setError(String(e)));
  }, [activeOrgId]);
  useEffect(load, [load]);

  if (error) {
    return (
      <Alert color="red" variant="light" data-testid="mail-platforms-error">
        {error}
      </Alert>
    );
  }
  if (!state || !activeOrgId) return null;

  const change = (platform: string, patch: Partial<Draft>) =>
    setDrafts((d) => ({ ...d, [platform]: { ...d[platform], ...patch } }));

  const run = async (platform: string, act: () => Promise<unknown>, done: string) => {
    setBusy(platform);
    setFailure(null);
    try {
      await act();
      notifySuccess(done);
      load();
    } catch (e) {
      setFailure({ platform, text: String(e) });
    } finally {
      setBusy("");
    }
  };

  return (
    <Stack gap="md">
      {state.platforms.map((p) => {
        const draft = drafts[p.platform] ?? draftOf(p);
        const id = `mail-platform-${p.platform}`;
        const chosen = draft.own_mailbox || draft.organisation_mailboxes;
        const client = needsClient(p, draft);
        // A platform with no credential of its own reads the organisation's mailboxes with its
        // client, and an entry that holds a client is one people can sign in with: while the
        // first tick is on, the second is true and cannot be unticked.
        const ownImplied = draft.organisation_mailboxes && !p.organisation_key_field;
        const own = draft.own_mailbox || ownImplied;
        return (
          <Card key={p.platform} withBorder data-testid={id}>
            <Group justify="space-between" mb="sm">
              <Title order={4}>{t(`mailPlatforms.platform.${p.platform}`)}</Title>
              <Badge color={p.configured ? "green" : "gray"} data-testid={`${id}-state`}>
                {p.configured ? t("mailPlatforms.connected") : t("mailPlatforms.notConnected")}
              </Badge>
            </Group>
            <FormLayout>
              {/* What the entry is for comes first; only the fields of what is ticked follow. */}
              <FormChecks>
                <FormField
                  size="short"
                  docs="sources/#google-workspace-and-microsoft-365"
                  help={
                    i18n.exists(`mailPlatforms.organisationGrant.${p.platform}`)
                      ? `${t("mailPlatforms.organisationMailboxesHelp")} ${t(`mailPlatforms.organisationGrant.${p.platform}`)}`
                      : t("mailPlatforms.organisationMailboxesHelp")
                  }
                >
                  <Checkbox
                    label={t("mailPlatforms.organisationMailboxes")}
                    checked={draft.organisation_mailboxes}
                    onChange={(e) =>
                      change(p.platform, { organisation_mailboxes: e.currentTarget.checked })
                    }
                    data-testid={`${id}-organisation-mailboxes`}
                  />
                </FormField>
                <FormField size="short">
                  <Checkbox
                    label={t("mailPlatforms.ownMailbox")}
                    checked={own}
                    disabled={ownImplied}
                    onChange={(e) => change(p.platform, { own_mailbox: e.currentTarget.checked })}
                    data-testid={`${id}-own-mailbox`}
                  />
                </FormField>
              </FormChecks>
              {/* What the platform is entered with for the organisation's mailboxes, where it has
                  anything of its own: the settings beside it, a credential, what to authorise. */}
              {draft.organisation_mailboxes &&
                (p.organisation_settings_fields.length > 0 || p.organisation_key_field) && (
                  <FieldGroup row>
                    {p.organisation_settings_fields.map((field) => (
                      <FormField
                        size="medium"
                        key={field}
                        docs="sources/#google-workspace-and-microsoft-365"
                        help={t(`mailPlatforms.settingHelp.${field}`)}
                      >
                        <TextInput
                          label={t(`mailPlatforms.setting.${field}`)}
                          required
                          value={draft.settings[field] ?? ""}
                          onChange={(e) =>
                            change(p.platform, {
                              settings: { ...draft.settings, [field]: e.currentTarget.value },
                            })
                          }
                          data-testid={`${id}-setting-${field}`}
                        />
                      </FormField>
                    ))}
                    {p.organisation_key_field && (
                      <FormField
                        size="long"
                        docs="sources/#google-workspace-and-microsoft-365"
                        help={t("mailPlatforms.organisationKeyHelp")}
                      >
                        <PasswordInput
                          label={t("mailPlatforms.organisationKey")}
                          required
                          value={draft.organisation_key}
                          onChange={(e) =>
                            change(p.platform, { organisation_key: e.currentTarget.value })
                          }
                          autoComplete="new-password"
                          data-testid={`${id}-organisation-key`}
                        />
                      </FormField>
                    )}
                  </FieldGroup>
                )}
              {/* Every scope readable at once: the line wraps, and Copy takes it whole. */}
              {draft.organisation_mailboxes && p.organisation_scopes.length > 0 && (
                <FieldGroup row>
                  <FormField size="long">
                    <Textarea
                      label={t("mailPlatforms.organisationScopes")}
                      value={p.organisation_scopes.join(",")}
                      readOnly
                      autosize
                      minRows={1}
                      data-testid={`${id}-organisation-scopes`}
                    />
                  </FormField>
                  <CopyButton value={p.organisation_scopes.join(",")}>
                    {({ copied, copy }) => (
                      <Button
                        variant="default"
                        onClick={copy}
                        data-testid={`${id}-organisation-scopes-copy`}
                      >
                        {copied ? t("mailPlatforms.copied") : t("mailPlatforms.copy")}
                      </Button>
                    )}
                  </CopyButton>
                </FieldGroup>
              )}
              {/* One person signing in returns to this address: it goes into the platform. */}
              {own &&
                (state.redirect_address ? (
                  <>
                    <FieldGroup row>
                      <FormField
                        size="long"
                        docs="sources/#google-workspace-and-microsoft-365"
                        help={t(`mailPlatforms.redirectHelp.${p.platform}`)}
                      >
                        <TextInput
                          label={t("mailPlatforms.redirectAddress")}
                          value={state.redirect_address}
                          readOnly
                          data-testid={`${id}-redirect`}
                        />
                      </FormField>
                      <CopyButton value={state.redirect_address}>
                        {({ copied, copy }) => (
                          <Button variant="default" onClick={copy} data-testid={`${id}-copy`}>
                            {copied ? t("mailPlatforms.copied") : t("mailPlatforms.copy")}
                          </Button>
                        )}
                      </CopyButton>
                    </FieldGroup>
                    <FormField size="full">
                      <Text size="xs" c="dimmed" data-testid={`${id}-same-address`}>
                        {t("mailPlatforms.sameAddressNote", {
                          origin: new URL(state.redirect_address).origin,
                        })}
                      </Text>
                    </FormField>
                  </>
                ) : (
                  <FormField size="full">
                    <Alert color="yellow" variant="light" data-testid={`${id}-no-redirect`}>
                      {t("mailPlatforms.redirectUnknown")}
                    </Alert>
                  </FormField>
                ))}
              {/* The client: its ID and its secret together. A platform with no credential of its
                  own for the organisation's mailboxes reads them with this client too. */}
              {client && (
                <FieldGroup>
                  <FormField size="medium">
                    <TextInput
                      label={t("mailPlatforms.clientId")}
                      required
                      value={draft.client_id}
                      onChange={(e) => change(p.platform, { client_id: e.currentTarget.value })}
                      autoComplete="off"
                      data-testid={`${id}-client-id`}
                    />
                  </FormField>
                  <FormField size="medium">
                    <PasswordInput
                      label={t("mailPlatforms.clientSecret")}
                      required
                      value={draft.client_secret}
                      onChange={(e) => change(p.platform, { client_secret: e.currentTarget.value })}
                      autoComplete="new-password"
                      data-testid={`${id}-client-secret`}
                    />
                  </FormField>
                </FieldGroup>
              )}
              {/* The platform's own settings are needed by every entry. */}
              {chosen &&
                p.settings_fields.map((field) => (
                  <FormField
                    size="medium"
                    key={field}
                    docs="sources/#google-workspace-and-microsoft-365"
                    help={t(`mailPlatforms.settingHelp.${field}`)}
                  >
                    <TextInput
                      label={t(`mailPlatforms.setting.${field}`)}
                      required
                      value={draft.settings[field] ?? ""}
                      onChange={(e) =>
                        change(p.platform, {
                          settings: { ...draft.settings, [field]: e.currentTarget.value },
                        })
                      }
                      data-testid={`${id}-setting-${field}`}
                    />
                  </FormField>
                ))}
              <FormFooter
                onSave={() =>
                  run(
                    p.platform,
                    () =>
                      putMailPlatform(activeOrgId, p.platform, {
                        // An entry with no client is sent an empty one, as the server has it.
                        client_id: client ? draft.client_id.trim() : "",
                        ...(client && draft.client_secret
                          ? { client_secret: draft.client_secret }
                          : {}),
                        settings: draft.settings,
                        organisation_mailboxes: draft.organisation_mailboxes,
                        ...(draft.organisation_key
                          ? { organisation_key: draft.organisation_key }
                          : {}),
                      }),
                    t("mailPlatforms.saved"),
                  )
                }
                saving={busy === p.platform}
                saveProps={{
                  "data-testid": `${id}-save`,
                  disabled: platformMissing(p, draft).length > 0,
                }}
              >
                {p.configured && (
                  <Button
                    variant="default"
                    color="red"
                    onClick={() =>
                      run(
                        p.platform,
                        () => deleteMailPlatform(activeOrgId, p.platform),
                        t("mailPlatforms.removed"),
                      )
                    }
                    disabled={busy === p.platform}
                    data-testid={`${id}-remove`}
                  >
                    {t("mailPlatforms.remove")}
                  </Button>
                )}
                {failure?.platform === p.platform && (
                  <Text size="sm" c="red" data-testid={`${id}-failure`}>
                    {failure.text}
                  </Text>
                )}
              </FormFooter>
            </FormLayout>
          </Card>
        );
      })}
    </Stack>
  );
}
