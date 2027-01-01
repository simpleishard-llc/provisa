// Copyright (c) 2026 Kenneth Stott
// Canary: e7f2a1b3-c4d5-6789-abcd-ef0123456789
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { DestructiveConfirmButton } from "./form/DestructiveConfirmButton";
import {
  Alert,
  Badge,
  Button,
  Group,
  Stack,
  Switch,
  Table,
  Text,
  TextInput,
  Title,
} from "@mantine/core";
import { ModalLayout } from "./modal/ModalLayout";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { useAuth } from "../context/AuthContext";
import { deleteAccount, leaveOrg, updateProfile } from "../api/admin";
import { PersonalAccessTokens } from "./PersonalAccessTokens";
import { FieldGroup, FormChecks, FormField, FormFooter, FormLayout } from "./form/FormLayout";
import { setPollyHintsOff, usePollyHintsOff } from "../context/pollyHints";

interface Props {
  onClose: () => void;
}

export function UserProfileModal({ onClose }: Props) {
  const { t } = useTranslation();
  const {
    displayName,
    email,
    userId,
    givenName,
    familyName,
    devMode,
    availableRoles,
    assignments,
    capabilities,
    orgMemberships,
    activeOrgId,
    refresh,
  } = useAuth();
  const [first, setFirst] = useState(givenName ?? "");
  const [last, setLast] = useState(familyName ?? "");
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  // REQ-1306/REQ-1307: leaving an org and deleting the account are the person's own acts, so they
  // live on their profile rather than under an admin page they may not be able to reach.
  const [membershipError, setMembershipError] = useState<string | null>(null);
  const [confirmDelete, setConfirmDelete] = useState("");
  const dirty = first !== (givenName ?? "") || last !== (familyName ?? "");
  // REQ-2432: the user setting that turns every Polly hint off, with the person's preferences.
  const pollyHintsOff = usePollyHintsOff();

  async function handleLeave(orgId: string) {
    setMembershipError(null);
    try {
      await leaveOrg(orgId);
      // The org list the session was built from has changed; a reload re-runs identity bootstrap.
      window.location.assign("/");
    } catch (e) {
      setMembershipError(e instanceof Error ? e.message : String(e));
    }
  }

  async function handleDeleteAccount() {
    setMembershipError(null);
    try {
      await deleteAccount(confirmDelete);
      window.location.assign("/");
    } catch (e) {
      setMembershipError(e instanceof Error ? e.message : String(e));
    }
  }

  async function handleSave() {
    setSaving(true);
    setSaveError(null);
    try {
      await updateProfile({ given_name: first.trim() || null, family_name: last.trim() || null });
      await refresh();
    } catch (e) {
      setSaveError(e instanceof Error ? e.message : t("userProfileModal.saveError"));
    } finally {
      setSaving(false);
    }
  }

  return (
    <ModalLayout
      opened
      onClose={onClose}
      title={t("userProfileModal.title")}
      // Wide enough for the token list's columns (its roles among them) without a sideways scroll.
      size={800}
      centered
      data-testid="user-profile-modal"
    >
      <Stack gap="lg">
        <section>
          <Title
            order={4}
            tt="uppercase"
            fz="0.75rem"
            c="dimmed"
            fw={600}
            mb="xs"
            style={{ letterSpacing: "0.05em" }}
          >
            {t("userProfileModal.identity")}
          </Title>
          {/* REQ-1263: the unsecured dev principal is not an account, so no name to edit or save. */}
          {!devMode && (
            <FormLayout>
              <FormField size="medium">
                <TextInput
                  label={t("userProfileModal.firstName")}
                  value={first}
                  onChange={(e) => setFirst(e.currentTarget.value)}
                  data-testid="profile-first-name"
                />
              </FormField>
              <FormField size="medium">
                <TextInput
                  label={t("userProfileModal.lastName")}
                  value={last}
                  onChange={(e) => setLast(e.currentTarget.value)}
                  data-testid="profile-last-name"
                />
              </FormField>
              {saveError && (
                <FormField size="full">
                  <Text fz="0.8rem" c="var(--reject)" data-testid="profile-save-error">
                    {saveError}
                  </Text>
                </FormField>
              )}
              <FormFooter
                onSave={handleSave}
                saving={saving}
                saveProps={{ "data-testid": "profile-save", disabled: !dirty }}
              />
            </FormLayout>
          )}
          <Table withRowBorders={false} verticalSpacing={4} fz="0.85rem" mt="md">
            <Table.Tbody>
              {displayName && (
                <Table.Tr>
                  <Table.Td c="dimmed" style={{ width: "max-content" }}>
                    {t("userProfileModal.name")}
                  </Table.Td>
                  <Table.Td>{displayName}</Table.Td>
                </Table.Tr>
              )}
              {email && (
                <Table.Tr>
                  <Table.Td c="dimmed">{t("userProfileModal.email")}</Table.Td>
                  <Table.Td>{email}</Table.Td>
                </Table.Tr>
              )}
              {userId && (
                <Table.Tr>
                  <Table.Td c="dimmed">{t("userProfileModal.userId")}</Table.Td>
                  <Table.Td ff="monospace">{userId}</Table.Td>
                </Table.Tr>
              )}
              {activeOrgId && (
                <Table.Tr>
                  <Table.Td c="dimmed">{t("userProfileModal.org")}</Table.Td>
                  <Table.Td>
                    {orgMemberships.find((m) => m.org_id === activeOrgId)?.org_name ?? activeOrgId}
                  </Table.Td>
                </Table.Tr>
              )}
              {devMode && (
                <Table.Tr>
                  <Table.Td c="dimmed">{t("userProfileModal.mode")}</Table.Td>
                  <Table.Td>
                    <Badge size="xs" color="gray" variant="filled">
                      {t("userProfileModal.devBadge")}
                    </Badge>
                  </Table.Td>
                </Table.Tr>
              )}
            </Table.Tbody>
          </Table>
        </section>

        <section>
          <Title
            order={4}
            tt="uppercase"
            fz="0.75rem"
            c="dimmed"
            fw={600}
            mb="xs"
            style={{ letterSpacing: "0.05em" }}
          >
            {t("userProfileModal.rolesAndDomainAccess")}
          </Title>
          {availableRoles.length === 0 ? (
            <Text fz="0.85rem" c="dimmed">
              {t("userProfileModal.noRolesAssigned")}
            </Text>
          ) : (
            <Table fz="0.82rem" withTableBorder={false}>
              <Table.Thead>
                <Table.Tr>
                  <Table.Th c="dimmed" fw={500}>
                    {t("userProfileModal.role")}
                  </Table.Th>
                  <Table.Th c="dimmed" fw={500}>
                    {t("userProfileModal.domains")}
                  </Table.Th>
                </Table.Tr>
              </Table.Thead>
              <Table.Tbody>
                {availableRoles.map((role) => {
                  const domains = assignments
                    .filter((a) => a.role_id === role.id)
                    .map((a) => a.domain_id);
                  return (
                    <Table.Tr key={role.id}>
                      <Table.Td ff="monospace">{role.id}</Table.Td>
                      <Table.Td>
                        {domains.length === 0 ? (
                          <Text component="span" c="dimmed">
                            —
                          </Text>
                        ) : domains.includes("*") ? (
                          <Text component="span" c="var(--approve)">
                            {t("userProfileModal.allDomains")}
                          </Text>
                        ) : (
                          domains.join(", ")
                        )}
                      </Table.Td>
                    </Table.Tr>
                  );
                })}
              </Table.Tbody>
            </Table>
          )}
        </section>

        <section>
          <Title
            order={4}
            tt="uppercase"
            fz="0.75rem"
            c="dimmed"
            fw={600}
            mb="xs"
            style={{ letterSpacing: "0.05em" }}
          >
            {t("userProfileModal.capabilities")}
          </Title>
          {capabilities.length === 0 ? (
            <Text fz="0.85rem" c="dimmed">
              {t("userProfileModal.noCapabilities")}
            </Text>
          ) : (
            <Group gap="xs">
              {capabilities.map((cap) => (
                <Badge
                  key={cap}
                  size="sm"
                  variant="outline"
                  color="gray"
                  ff="monospace"
                  tt="none"
                  fw={400}
                >
                  {cap}
                </Badge>
              ))}
            </Group>
          )}
        </section>

        <section data-testid="profile-preferences">
          <Title
            order={4}
            tt="uppercase"
            fz="0.75rem"
            c="dimmed"
            fw={600}
            mb="xs"
            style={{ letterSpacing: "0.05em" }}
          >
            {t("userProfileModal.preferencesHeading")}
          </Title>
          <FormLayout>
            <FormChecks>
              <FormField
                size="medium"
                docs="features/#chat-assistant"
                help={t("userProfileModal.pollyHintsHelp")}
              >
                <Switch
                  data-testid="pref-polly-hints"
                  label={t("userProfileModal.pollyHints")}
                  checked={!pollyHintsOff}
                  onChange={(e) => setPollyHintsOff(!e.currentTarget.checked)}
                />
              </FormField>
            </FormChecks>
          </FormLayout>
        </section>

        {/* REQ-1263: leaving an org is an account action; the dev principal has no account. */}
        {!devMode && (
          <section data-testid="profile-memberships">
            <Title
              order={4}
              tt="uppercase"
              fz="0.75rem"
              c="dimmed"
              fw={600}
              mb="xs"
              style={{ letterSpacing: "0.05em" }}
            >
              {t("userProfileModal.membershipsHeading")}
            </Title>
            {membershipError && (
              <Alert color="red" mb="xs" data-testid="profile-membership-error">
                {membershipError}
              </Alert>
            )}
            {orgMemberships.length === 0 ? (
              <Text fz="0.85rem" c="dimmed">
                {t("userProfileModal.noMemberships")}
              </Text>
            ) : (
              <Table fz="0.82rem" withTableBorder={false}>
                <Table.Tbody>
                  {orgMemberships.map((m) => (
                    <Table.Tr key={m.org_id}>
                      <Table.Td>{m.org_name}</Table.Td>
                      <Table.Td ta="right">
                        <Button
                          data-changes="true"
                          size="compact-xs"
                          variant="default"
                          onClick={() => handleLeave(m.org_id)}
                          data-testid={`profile-leave-${m.org_id}`}
                        >
                          {t("userProfileModal.leaveOrg")}
                        </Button>
                      </Table.Td>
                    </Table.Tr>
                  ))}
                </Table.Tbody>
              </Table>
            )}
            <Text fz="0.8rem" c="dimmed" mt="xs">
              {t("userProfileModal.leaveHelp")}
            </Text>
          </section>
        )}

        {/* REQ-1263: a personal access token is a person's credential for the protocols that
            authenticate. With no auth provider (dev mode) the viewer is the unsecured dev
            principal, not an account: every protocol accepts it without a credential and
            /auth/tokens has no owner to answer for, so the section is not offered. */}
        {!devMode && (
          <section data-testid="profile-tokens">
            <Title
              order={4}
              tt="uppercase"
              fz="0.75rem"
              c="dimmed"
              fw={600}
              mb="xs"
              style={{ letterSpacing: "0.05em" }}
            >
              {t("userProfileModal.patHeading")}
            </Title>
            <PersonalAccessTokens />
          </section>
        )}

        {/* REQ-1263: no account to delete for the dev principal. */}
        {!devMode && (
          <section data-testid="profile-delete-account">
            <Title
              order={4}
              tt="uppercase"
              fz="0.75rem"
              c="dimmed"
              fw={600}
              mb="xs"
              style={{ letterSpacing: "0.05em" }}
            >
              {t("userProfileModal.deleteAccountHeading")}
            </Title>
            <Text fz="0.85rem" c="dimmed" mb="xs">
              {t("userProfileModal.deleteAccountHelp")}
            </Text>
            <FormLayout>
              {/* The confirmation and the button it unlocks: one row, the button level with the box. */}
              <FieldGroup row>
                <FormField size="medium">
                  <TextInput
                    label={t("userProfileModal.deleteAccountConfirmLabel", { userId })}
                    value={confirmDelete}
                    onChange={(e) => setConfirmDelete(e.currentTarget.value)}
                    data-testid="profile-delete-confirm"
                  />
                </FormField>
                <DestructiveConfirmButton
                  disabled={!userId || confirmDelete !== userId}
                  onClick={handleDeleteAccount}
                  testId="profile-delete-submit"
                >
                  {t("userProfileModal.deleteAccountButton")}
                </DestructiveConfirmButton>
              </FieldGroup>
            </FormLayout>
          </section>
        )}
      </Stack>
    </ModalLayout>
  );
}
