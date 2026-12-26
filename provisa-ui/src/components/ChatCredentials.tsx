// Copyright (c) 2026 Kenneth Stott
// Canary: 8625e03c-8797-44d2-ba8d-114900b4dfd2
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2457: the form Polly opens for a source's credentials. The server draws it up
// (provisa/api/mcp/request_credentials.py): nothing on it is Polly's wording. What is typed here is
// held in this component alone and sent in one request, to the secrets endpoint the secrets page
// uses; what comes out of it is the references, or that the user cancelled.

import { useState, type FormEvent } from "react";
import {
  Alert,
  Box,
  Button,
  Paper,
  PasswordInput,
  SegmentedControl,
  Text,
  TextInput,
} from "@mantine/core";
import { useTranslation } from "react-i18next";
import { putSecret, SecretExists, type Vault } from "../api/secrets";
import { shownDestinations } from "../lib/secretHostConfirm";
import { serverMessage } from "../i18n/serverMessage";
import { signInSource, SignInRefused } from "../lib/sourceSignIn";
import type { CredentialsAnswer, CredentialsForm } from "../mcp/clientTools";
import { DestructiveConfirmButton } from "./form/DestructiveConfirmButton";
import { FormField, FormFooter, FormLayout } from "./form/FormLayout";
import { WRAP } from "./chatWrap";

function said(error: unknown, fallback: string): string {
  if (error instanceof SignInRefused) {
    return serverMessage(
      { code: error.code, params: error.params, detail: error.message },
      fallback,
    );
  }
  return error instanceof Error && error.message ? error.message : fallback;
}

export function ChatCredentials({
  form,
  onAnswer,
}: {
  form: CredentialsForm;
  onAnswer: (answer: CredentialsAnswer) => void;
}) {
  const { t } = useTranslation();
  const [values, setValues] = useState<Record<string, string>>({});
  const [names, setNames] = useState<Record<string, string>>(() =>
    Object.fromEntries(form.fields.map((f) => [f.name, f.secret_name])),
  );
  const [vault, setVault] = useState<Vault>(form.vaults[0]);
  const [references, setReferences] = useState<Record<string, string>>({});
  // The secret of the same name found on saving: replaced only once the user says so.
  const [existing, setExisting] = useState<SecretExists | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [working, setWorking] = useState(false);

  const left = form.fields.filter((f) => !(f.name in references));
  const signIn = form.sign_in;

  const save = async (replacing: string | null) => {
    setWorking(true);
    setProblem(null);
    setExisting(null);
    const saved = { ...references };
    try {
      for (const field of left) {
        const name = names[field.name].trim();
        const secret = await putSecret(form.org_id, vault, name, {
          value: values[field.name],
          description: `${form.source_id} (${form.type_label})`,
          hosts: form.hosts,
          replace: name === replacing,
        });
        saved[field.name] = secret.reference;
        setReferences({ ...saved });
        setValues((v) => ({ ...v, [field.name]: "" }));
      }
      if (!signIn) onAnswer({ cancelled: false, references: saved });
    } catch (error) {
      if (error instanceof SecretExists) setExisting(error);
      else setProblem(said(error, t("chatCredentials.saveFailed")));
    } finally {
      setWorking(false);
    }
  };

  const connect = async () => {
    if (!signIn) return;
    setWorking(true);
    setProblem(null);
    try {
      const done = await signInSource({
        source_id: form.source_id,
        kind: signIn.kind,
        account: signIn.account,
        mapping: signIn.mapping,
        ...(signIn.client_id !== undefined && signIn.client_secret_field !== undefined
          ? {
              client: {
                client_id: signIn.client_id,
                client_secret: references[signIn.client_secret_field],
              },
            }
          : {}),
      });
      onAnswer({ cancelled: false, references, account: done.account });
    } catch (error) {
      setProblem(said(error, t("chatCredentials.signInFailed")));
    } finally {
      setWorking(false);
    }
  };

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (left.length > 0) void save(null);
  };

  const complete = left.every((f) => values[f.name] && names[f.name].trim());
  const action =
    left.length === 0 ? (
      <Button
        onClick={() => void connect()}
        loading={working}
        data-testid="chat-credentials-sign-in"
      >
        {t("chatCredentials.signIn", { type: form.type_label })}
      </Button>
    ) : existing ? (
      <DestructiveConfirmButton
        onClick={() => void save(existing.secretName)}
        loading={working}
        testId="chat-credentials-replace"
      >
        {t("chatCredentials.replace")}
      </DestructiveConfirmButton>
    ) : undefined;

  return (
    <Box
      data-testid="chat-credentials"
      role="dialog"
      aria-label={t("chatCredentials.title", { type: form.type_label })}
      style={{
        position: "absolute",
        inset: 0,
        overflowY: "auto",
        padding: "var(--mantine-spacing-md)",
        background: "rgba(0, 0, 0, 0.12)",
        zIndex: 20,
      }}
    >
      <Paper shadow="md" radius="md" p="md" withBorder maw={440} mx="auto">
        <form onSubmit={submit} autoComplete="off">
          <FormLayout>
            <FormField size="full">
              <Text fw={600} size="sm">
                {t("chatCredentials.title", { type: form.type_label })}
              </Text>
              <Text size="sm" style={WRAP} data-testid="chat-credentials-source">
                {t("chatCredentials.source", { source: form.source_id })}
              </Text>
              <Text size="sm" style={WRAP} data-testid="chat-credentials-hosts">
                {t("chatCredentials.sentTo", { hosts: form.hosts.join(", ") })}
              </Text>
              {form.fields.length > 0 && (
                <Text size="sm" data-testid="chat-credentials-vault">
                  {t(vault === "org" ? "chatCredentials.keptOrg" : "chatCredentials.keptUser")}
                </Text>
              )}
            </FormField>
            {form.vaults.length > 1 && (
              <FormField size="full">
                <SegmentedControl
                  aria-label={t("chatCredentials.vault")}
                  value={vault}
                  disabled={working || Object.keys(references).length > 0}
                  onChange={(chosen) => {
                    setExisting(null);
                    setVault(chosen as Vault);
                  }}
                  data={form.vaults.map((v) => ({
                    value: v,
                    label: t(v === "org" ? "chatCredentials.org" : "chatCredentials.user"),
                  }))}
                />
              </FormField>
            )}
            {form.fields.map((field) =>
              field.name in references ? (
                <FormField size="full" key={field.name}>
                  <Text size="sm" style={WRAP} data-testid={`chat-credentials-saved-${field.name}`}>
                    {t("chatCredentials.saved", { name: names[field.name].trim() })}
                  </Text>
                </FormField>
              ) : (
                <FormField size="full" key={field.name}>
                  <PasswordInput
                    label={t(`chatCredentials.field.${field.name}`)}
                    value={values[field.name] ?? ""}
                    onChange={(e) => {
                      const value = e.currentTarget.value;
                      setValues((v) => ({ ...v, [field.name]: value }));
                    }}
                    disabled={working}
                    required
                    autoComplete="new-password"
                    data-testid={`chat-credentials-value-${field.name}`}
                  />
                  <TextInput
                    mt="xs"
                    label={t("chatCredentials.name")}
                    value={names[field.name]}
                    onChange={(e) => {
                      const name = e.currentTarget.value;
                      setExisting(null);
                      setNames((n) => ({ ...n, [field.name]: name }));
                    }}
                    disabled={working}
                    required
                    data-testid={`chat-credentials-name-${field.name}`}
                  />
                </FormField>
              ),
            )}
            {existing && (
              <FormField size="full">
                <Alert color="orange" data-testid="chat-credentials-exists">
                  <Text size="sm" style={WRAP}>
                    {existing.message}
                  </Text>
                  <Text size="sm" style={WRAP}>
                    {existing.hosts
                      ? t("chatCredentials.replaceAskHosts", {
                          name: existing.secretName,
                          saved: shownDestinations(existing.hosts, (source) =>
                            t("chatCredentials.codeOf", { source }),
                          ),
                          used: form.hosts.join(", "),
                        })
                      : t("chatCredentials.replaceAsk", { name: existing.secretName })}
                  </Text>
                  {existing.stops.length > 0 && (
                    <Text size="sm" style={WRAP} data-testid="chat-credentials-stops">
                      {t("chatCredentials.replaceStops", {
                        uses: existing.stops
                          .map((use) =>
                            use.sends_to.length > 0
                              ? `${use.place} (${use.sends_to.join(", ")})`
                              : use.place,
                          )
                          .join("; "),
                      })}
                    </Text>
                  )}
                </Alert>
              </FormField>
            )}
            {problem && (
              <FormField size="full">
                <Alert color="red" data-testid="chat-credentials-problem">
                  {problem}
                </Alert>
              </FormField>
            )}
            <FormFooter
              submit={action === undefined}
              saving={working}
              saveProps={{ disabled: !complete, "data-testid": "chat-credentials-save" }}
              onCancel={() => onAnswer({ cancelled: true, references })}
              cancelProps={{ disabled: working && left.length > 0 }}
              action={action}
            />
          </FormLayout>
        </form>
      </Paper>
    </Box>
  );
}
