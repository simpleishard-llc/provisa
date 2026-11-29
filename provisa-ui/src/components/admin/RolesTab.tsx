// Copyright (c) 2026 Kenneth Stott
// Canary: 5f6d7095-5246-445f-bb37-5106cc619ea2
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { CapabilityNames } from "../../pages/security/CapabilityNames";
import { useState, useEffect } from "react";
import { useTranslation } from "react-i18next";
import { ConfirmDialog } from "../ConfirmDialog";
import { ActionIcon, Stack, Table, Title } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { Trash2 } from "lucide-react";
import { fetchOrgRoles, deleteOrgRole } from "../../api/admin";
import type { Role } from "../../types/auth";
import { ListTable, ListHead, ListRow, ListEmpty, ListItems, ListPager } from "../list/ListTable";
import { useListSortGroup, type ListColumn } from "../list/useListSortGroup";

interface RolesTabProps {
  orgId: string;
}

export function RolesTab({ orgId }: RolesTabProps) {
  const { t } = useTranslation();
  const [orgRoles, setOrgRoles] = useState<Role[]>([]);

  useEffect(() => {
    fetchOrgRoles(orgId)
      .then(setOrgRoles)
      .catch(() => setOrgRoles([]));
  }, [orgId]);

  const handleDeleteOrgRole = async (roleId: string) => {
    await deleteOrgRole(orgId, roleId);
    setOrgRoles((prev) => prev.filter((r) => r.id !== roleId));
    notifications.show({ message: t("rolesTab.deleted", { roleId }) });
  };

  // REQ-1940: sort and group are the shared list mechanism.
  const roleColumns: ListColumn<Role>[] = [
    { key: "id", label: t("rolesTab.colId"), sortValue: (r) => r.id },
    // REQ-2080: what each role is for, shown even where its definition is withheld.
    { key: "description", label: t("rolesTab.colDescription"), sortValue: (r) => r.description },
    {
      key: "capabilities",
      label: t("rolesTab.colCapabilities"),
      sortValue: (r) => r.capabilities.join(", "),
      groupValue: (r) => r.capabilities.join(", "),
    },
    {
      key: "domains",
      label: t("rolesTab.colDomainAccess"),
      sortValue: (r) => r.domain_access.join(", "),
      groupValue: (r) => r.domain_access.join(", ") || t("rolesTab.noDomains"),
    },
  ];
  const sortGroup = useListSortGroup(orgRoles, roleColumns, "org-roles");

  return (
    <Stack gap="md">
      <Title order={4}>{t("rolesTab.heading", { orgId })}</Title>
      <ListTable minWidth={640} testId="org-roles-list">
        <ListHead
          sortGroup={sortGroup}
          columns={[
            { col: "id" },
            { col: "description" },
            { col: "capabilities" },
            { col: "domains" },
            t("rolesTab.colActions"),
          ]}
        />
        <Table.Tbody>
          {orgRoles.length === 0 && <ListEmpty colSpan={5}>{t("rolesTab.empty")}</ListEmpty>}
          <ListItems
            state={sortGroup}
            colSpan={5}
            rowKey={(role) => role.id}
            render={(role) => (
              <ListRow>
                <Table.Td>{role.id}</Table.Td>
                <Table.Td data-testid={`role-description-${role.id}`}>{role.description}</Table.Td>
                {role.detailsHidden ? (
                  <Table.Td colSpan={3} c="dimmed" data-testid={`role-details-hidden-${role.id}`}>
                    {t("rolesTab.detailsHidden")}
                  </Table.Td>
                ) : (
                  <>
                    <Table.Td>
                      <CapabilityNames
                        capabilities={role.capabilities}
                        regions={role.residencyValues}
                      />
                    </Table.Td>
                    <Table.Td data-testid={`role-domains-${role.id}`}>
                      {/* A role reaches the domains it lists; an empty list is none, not all. */}
                      {role.domain_access.join(", ") || t("rolesTab.noDomains")}
                    </Table.Td>
                    <Table.Td>
                      {/* REQ-2155: a standard role is Provisa's and locked; it is never deleted. */}
                      {!role.standard && (
                        <ConfirmDialog
                          title={t("rolesTab.deleteRoleTitle", { roleId: role.id })}
                          consequence={t("rolesTab.deleteRoleConsequence")}
                          confirmLabel={t("common.delete")}
                          onConfirm={() => handleDeleteOrgRole(role.id)}
                        >
                          {(open) => (
                            <ActionIcon
                              variant="subtle"
                              color="red"
                              aria-label={t("rolesTab.deleteRole", { roleId: role.id })}
                              data-testid={`delete-role-${role.id}`}
                              onClick={open}
                            >
                              <Trash2 size={14} />
                            </ActionIcon>
                          )}
                        </ConfirmDialog>
                      )}
                    </Table.Td>
                  </>
                )}
              </ListRow>
            )}
          />
        </Table.Tbody>
      </ListTable>
      <ListPager state={sortGroup} />
    </Stack>
  );
}
