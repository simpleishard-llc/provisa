// Copyright (c) 2026 Kenneth Stott
// Canary: f64dac21-019f-4e83-ab7b-66973fac09e7
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { PageLoading } from "../PageLoading";
import { notifySuccess } from "../../lib/notifySuccess";
import { Alert, Badge, Button, Code, Group, Stack, Text, TextInput } from "@mantine/core";
import { Select } from "../Select";
import { missingRequired, secretPlaceholder, seedFields } from "./secretFields";
import { PlatformRequired } from "./PlatformRequired";
import { isForbidden } from "./isForbidden";
import {
  fetchEncryption,
  setEncryption,
  generateEncryptionKey,
  type EncryptionState,
} from "../../api/admin";
import { FormField, FormFooter, FormLayout } from "../form/FormLayout";

// REQ-918: manage the encryption provider + master key. Switching PROVIDER (Save) binds at
// startup, so that change takes effect on restart. Generating/rotating a master key under the
// CURRENT "local" provider (REQ-1801) is different: it stores the key in the OS keychain and
// rebuilds the running process's encryption service immediately — no restart, ever.
export function EncryptionTab() {
  const { t } = useTranslation();
  const [s, setS] = useState<EncryptionState | null>(null);
  const [provider, setProvider] = useState("null");
  const [keyId, setKeyId] = useState("");
  // Per-provider config field values (keyed by provider → config_key).
  const [config, setConfig] = useState<Record<string, Record<string, string>>>({});
  const [saving, setSaving] = useState(false);
  const [generating, setGenerating] = useState(false);
  const [restartMsg, setRestartMsg] = useState("");
  const [error, setError] = useState("");
  const [forbidden, setForbidden] = useState(false);

  const load = () =>
    fetchEncryption()
      .then((e) => {
        setS(e);
        setProvider(e.provider);
        setKeyId(e.key_id ?? "");
        // REQ-1575: the server sends every field EXCEPT the secret ones. A secret field seeds
        // empty and is only sent back if it is typed into, so saving the form cannot overwrite a
        // stored credential with a mask of itself.
        const seeded: Record<string, Record<string, string>> = {};
        for (const p of e.providers) {
          seeded[p.key] = seedFields(p.config_fields, e.config[p.key]);
        }
        setConfig(seeded);
      })
      .catch((e) => (isForbidden(e) ? setForbidden(true) : setError(String(e))));

  useEffect(() => {
    load();
  }, []);

  const current = useMemo(() => s?.providers.find((p) => p.key === provider), [s, provider]);
  const unavailable = current ? !current.available : false;
  // A credential already on file satisfies its required field without being retyped (REQ-1575).
  const incomplete = missingRequired(
    current?.config_fields ?? [],
    config[provider],
    s?.secret_set?.[provider],
  );

  const setField = (key: string, value: string) =>
    setConfig((c) => ({ ...c, [provider]: { ...(c[provider] ?? {}), [key]: value } }));

  const save = async () => {
    setSaving(true);
    setRestartMsg("");
    setError("");
    try {
      const res = await setEncryption({
        provider,
        key_id: keyId || null,
        config: config[provider] ?? {},
      });
      // REQ-2386: a save that needs a restart stays inline as a warning; a plain save is a toast.
      if (res.restart_required) setRestartMsg(t("encryptionTab.savedRestartRequired"));
      else notifySuccess(t("encryptionTab.saved"));
      load();
    } catch (e) {
      setError(String(e));
    } finally {
      setSaving(false);
    }
  };

  const generate = async () => {
    setGenerating(true);
    setRestartMsg("");
    setError("");
    try {
      // REQ-1574: the response carries no key material. A deployment with no keychain to hold the
      // key is a 503 with instructions, not a key printed on the screen.
      const res = await generateEncryptionKey({ key_id: keyId || null });
      notifySuccess(t("encryptionTab.keyGeneratedStored", { keyId: res.key_id }));
      load();
    } catch (e) {
      setError(String(e));
    } finally {
      setGenerating(false);
    }
  };

  if (forbidden) return <PlatformRequired />;
  if (error && !s) return <Alert color="red">{error}</Alert>;
  if (!s) return <PageLoading message={t("encryptionTab.loading")} />;

  const providerData = s.providers.map((p) => ({
    value: p.key,
    label:
      p.label +
      (p.key === s.provider ? t("encryptionTab.providerCurrentSuffix") : "") +
      (p.available ? "" : t("encryptionTab.providerComingSoonSuffix")),
    disabled: !p.available,
  }));

  return (
    <Stack gap="md">
      <Text c="dimmed">{t("encryptionTab.intro")}</Text>

      <FormLayout>
        <FormField size="medium">
          <Select
            label={t("encryptionTab.providerLabel")}
            data={providerData}
            value={provider}
            onChange={(v) => v && setProvider(v)}
            allowDeselect={false}
            data-testid="encryption-provider-select"
          />
        </FormField>
        {current && (
          <FormField size="full">
            <Text c="dimmed" fz="xs">
              {current.description}
            </Text>
          </FormField>
        )}

        {unavailable && (
          <FormField size="full">
            <Alert color="yellow" variant="light" data-testid="encryption-unavailable">
              {t("encryptionTab.unavailableNote")}
            </Alert>
          </FormField>
        )}

        {/* Generic per-provider config fields (e.g. KMS key ARN / region) driven by the registry. */}
        {(current?.config_fields ?? []).map((f) => (
          <FormField size="medium" key={f.config_key}>
            <TextInput
              label={f.label}
              required={f.required}
              placeholder={
                secretPlaceholder(f, s.secret_set?.[provider], {
                  set: t("encryptionTab.secretOnFile"),
                  unset: t("encryptionTab.secretNotSet"),
                }) ?? f.placeholder
              }
              type={f.secret ? "password" : "text"}
              value={config[provider]?.[f.config_key] ?? ""}
              onChange={(e) => setField(f.config_key, e.currentTarget.value)}
              data-testid={`encryption-field-${f.config_key}`}
            />
          </FormField>
        ))}

        {provider === "local" && (
          <>
            <FormField size="medium">
              <TextInput
                label={t("encryptionTab.keyIdLabel")}
                placeholder={t("encryptionTab.keyIdPlaceholder")}
                value={keyId}
                onChange={(e) => setKeyId(e.currentTarget.value)}
              />
            </FormField>

            <FormField size="full">
              <Group gap="sm" align="center">
                <Text>
                  {t("encryptionTab.masterKeyLabel")}{" "}
                  {s.key_present ? (
                    <Badge color="green" variant="light">
                      {t("encryptionTab.masterKeyPresent")}
                    </Badge>
                  ) : (
                    <Badge color="red" variant="light">
                      {t("encryptionTab.masterKeyMissing")}
                    </Badge>
                  )}
                </Text>
                {/* REQ-918: a key is provisioned, never replaced. Once one is in use it is shown by
                  its fingerprint and there is nothing to generate: a new key would open nothing
                  written under the first. */}
                {s.key_fingerprint ? (
                  <Text data-testid="master-key-fingerprint">
                    {t("encryptionTab.fingerprintLabel")} <Code>{s.key_fingerprint}</Code>
                  </Text>
                ) : (
                  <Button
                    data-changes="true"
                    variant="default"
                    onClick={generate}
                    loading={generating}
                    data-testid="generate-key-button"
                  >
                    {t("encryptionTab.generateKey")}
                  </Button>
                )}
              </Group>
            </FormField>
          </>
        )}
      </FormLayout>

      <Alert color="yellow" variant="light">
        {s.restart_required_note}
      </Alert>

      <FormFooter
        onSave={save}
        saving={saving}
        saveProps={{ "data-testid": "save-encryption-button", disabled: unavailable || incomplete }}
      >
        {restartMsg && <Text c="orange">{restartMsg}</Text>}
        {error && <Text c="red">{error}</Text>}
      </FormFooter>
    </Stack>
  );
}
