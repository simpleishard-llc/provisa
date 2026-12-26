// Copyright (c) 2026 Kenneth Stott
// Canary: 3e757506-c93b-41d8-a0a1-568facc1aeab
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1486: the org_admin's branding editor.
//
// Five text fields and a logo. The server validates every one of them (core/org_branding.py) and
// answers 422 with the offending field, which is what lands in the error alert — the page does not
// keep its own copy of the rules.

import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { FormField, FormFooter, FormLayout } from "./form/FormLayout";
import {
  Button,
  ColorInput,
  FileButton,
  Group,
  Image,
  Stack,
  Text,
  Textarea,
  TextInput,
} from "@mantine/core";
import { ModalLayout } from "./modal/ModalLayout";
import { notifications } from "@mantine/notifications";
import type { OrgBranding } from "../api/branding";
import {
  deleteOrgLogo,
  fetchOrgBranding,
  previewInviteMessage,
  publicLogoUrl,
  saveOrgBranding,
  uploadOrgLogo,
} from "../api/branding";
import { applyOrgBranding } from "../lib/orgBranding";

export function OrgBrandingSettings({
  orgId,
  onError,
}: {
  orgId: string;
  onError: (e: unknown) => void;
}) {
  const { t } = useTranslation();
  const [branding, setBranding] = useState<OrgBranding>({});
  const [hasLogo, setHasLogo] = useState(false);
  // Bumped after every logo write so the preview <img> refetches instead of showing the old bytes.
  const [logoVersion, setLogoVersion] = useState(0);
  const resetFile = useRef<() => void>(null);
  // The picker's hidden file input, named for assistive tech and found by tests.
  const logoInput = {
    "aria-label": t("orgBranding.logoLabel"),
    "data-testid": "branding-logo-input",
  };
  const [preview, setPreview] = useState<{ subject: string; html: string } | null>(null);

  useEffect(() => {
    fetchOrgBranding(orgId)
      .then((read) => {
        setBranding(read.branding);
        setHasLogo(read.logo_media_type !== null);
      })
      .catch(onError);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- onError is re-created each render, so depending on it refetches in a loop; the read is keyed on the org alone
  }, [orgId]);

  const field = (key: keyof OrgBranding) => ({
    value: branding[key] ?? "",
    onChange: (e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) =>
      setBranding((prev) => ({ ...prev, [key]: e.currentTarget.value })),
  });

  const handleSave = async () => {
    try {
      const saved = await saveOrgBranding(orgId, branding);
      setBranding(saved);
      applyOrgBranding(saved);
      notifications.show({ color: "green", message: t("orgBranding.saved") });
    } catch (e) {
      onError(e);
    }
  };

  const handlePreview = async () => {
    try {
      setPreview(await previewInviteMessage(orgId, branding));
    } catch (e) {
      onError(e);
    }
  };

  const handleUpload = async (file: File) => {
    try {
      await uploadOrgLogo(orgId, file);
      setHasLogo(true);
      setLogoVersion((v) => v + 1);
      notifications.show({ color: "green", message: t("orgBranding.logoSaved") });
    } catch (e) {
      onError(e);
    }
  };

  const handleRemoveLogo = async () => {
    try {
      await deleteOrgLogo(orgId);
      setHasLogo(false);
      setLogoVersion((v) => v + 1);
      notifications.show({ color: "green", message: t("orgBranding.logoRemoved") });
    } catch (e) {
      onError(e);
    }
  };

  return (
    <FormLayout data-testid="org-branding-settings">
      <Text c="dimmed" size="sm">
        {t("orgBranding.help")}
      </Text>

      <FormField size="medium" hint={t("orgBranding.displayNameDesc")}>
        <TextInput
          label={t("orgBranding.displayNameLabel")}
          data-testid="branding-display-name"
          {...field("display_name")}
        />
      </FormField>
      <FormField
        size="short"
        docs="features/#organizations"
        help={t("orgBranding.primaryColorDesc")}
      >
        <ColorInput
          label={t("orgBranding.primaryColorLabel")}
          format="hex"
          value={branding.primary_color ?? ""}
          onChange={(value) => setBranding((prev) => ({ ...prev, primary_color: value }))}
          data-testid="branding-primary-color"
        />
      </FormField>
      <FormField
        size="short"
        docs="features/#organizations"
        help={t("orgBranding.accentColorDesc")}
      >
        <ColorInput
          label={t("orgBranding.accentColorLabel")}
          format="hex"
          value={branding.accent_color ?? ""}
          onChange={(value) => setBranding((prev) => ({ ...prev, accent_color: value }))}
          data-testid="branding-accent-color"
        />
      </FormField>
      <FormField size="full" hint={t("orgBranding.welcomeDesc")}>
        <Textarea
          label={t("orgBranding.welcomeLabel")}
          autosize
          minRows={2}
          data-testid="branding-welcome"
          {...field("welcome_message")}
        />
      </FormField>
      <FormField size="full" hint={t("orgBranding.inviteDesc")}>
        <Textarea
          label={t("orgBranding.inviteLabel")}
          autosize
          minRows={2}
          data-testid="branding-invite-message"
          {...field("invite_message")}
        />
      </FormField>

      <FormField size="full">
        <Stack gap="xs">
          <Text size="sm" fw={500}>
            {t("orgBranding.logoLabel")}
          </Text>
          <Text c="dimmed" size="xs">
            {t("orgBranding.logoDesc")}
          </Text>
          {hasLogo ? (
            <Image
              src={`${publicLogoUrl(orgId)}&v=${logoVersion}`}
              alt={branding.display_name ?? orgId}
              h={48}
              w="auto"
              fit="contain"
              data-testid="branding-logo-preview"
            />
          ) : (
            <Text c="dimmed" size="sm" data-testid="branding-no-logo">
              {t("orgBranding.noLogo")}
            </Text>
          )}
          <Group gap="xs">
            <FileButton
              resetRef={resetFile}
              accept="image/png,image/jpeg,image/svg+xml,image/webp"
              inputProps={logoInput}
              onChange={(file) => {
                // Cleared so the same file can be chosen again after a failed upload.
                resetFile.current?.();
                if (file) void handleUpload(file);
              }}
            >
              {(props) => (
                <Button
                  {...props}
                  variant="default"
                  size="compact-sm"
                  data-testid="branding-logo-upload"
                >
                  {hasLogo ? t("orgBranding.replaceLogo") : t("orgBranding.uploadLogo")}
                </Button>
              )}
            </FileButton>
            {hasLogo && (
              <Button
                data-changes="true"
                variant="light"
                color="red"
                size="compact-sm"
                onClick={handleRemoveLogo}
                data-testid="branding-logo-remove"
              >
                {t("orgBranding.removeLogo")}
              </Button>
            )}
          </Group>
        </Stack>
      </FormField>

      <FormFooter onSave={handleSave} saveProps={{ "data-testid": "branding-save" }}>
        <Button variant="default" onClick={handlePreview} data-testid="branding-preview-invite">
          {t("orgBranding.previewInvite")}
        </Button>
      </FormFooter>

      <ModalLayout
        opened={preview !== null}
        onClose={() => setPreview(null)}
        title={t("orgBranding.previewTitle")}
        size="lg"
        transitionProps={{ duration: 0 }}
      >
        {preview && (
          <Stack gap="xs" data-testid="branding-preview-modal">
            <Text size="sm" fw={500}>
              {t("orgBranding.previewSubject", { subject: preview.subject })}
            </Text>
            {/* The message is HTML written for a mail client; an iframe keeps its styles out of the
                app, and the empty sandbox keeps anything in it from running. */}
            <iframe
              title={t("orgBranding.previewTitle")}
              srcDoc={preview.html}
              sandbox=""
              style={{ width: "100%", height: 520, border: "none" }}
              data-testid="branding-preview-frame"
            />
          </Stack>
        )}
      </ModalLayout>
    </FormLayout>
  );
}
