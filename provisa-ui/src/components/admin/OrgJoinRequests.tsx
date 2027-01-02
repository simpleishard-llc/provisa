// Copyright (c) 2026 Kenneth Stott
// Canary: 0ece4c63-cde4-4bc9-b6db-9ad0036629a1
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1251: the open requests to join an org, each approved or denied by its administrator.

import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Badge, Button, Group, Stack, Table, Text } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { decideOrgJoinRequest, fetchOrgJoinRequests, type OrgJoinRequest } from "../../api/admin";
import { RelativeTime } from "../RelativeTime";
import { EmptyState } from "../list/EmptyState";
import { ListPager, ListTable } from "../list/ListTable";
import { useListPage } from "../list/useListSortGroup";

const refused = (e: unknown) => notifications.show({ color: "red", message: (e as Error).message });

export function OrgJoinRequests({
  orgId,
  onApproved,
}: {
  orgId: string;
  /** A person became a member of the org. */
  onApproved: () => void;
}) {
  const { t } = useTranslation();
  const [requests, setRequests] = useState<OrgJoinRequest[] | null>(null);
  const [deciding, setDeciding] = useState<string | null>(null);
  const page = useListPage<OrgJoinRequest>(requests ?? [], "org-join-requests", { of: orgId });

  const load = useCallback(
    () => fetchOrgJoinRequests(orgId).then(setRequests).catch(refused),
    [orgId],
  );
  useEffect(() => {
    void load();
  }, [load]);

  const decide = async (request: OrgJoinRequest, decision: "approve" | "deny") => {
    const person = request.display_name ?? request.email ?? request.user_id;
    setDeciding(request.id);
    try {
      await decideOrgJoinRequest(orgId, request.id, decision);
      notifications.show({
        color: decision === "approve" ? "green" : undefined,
        message: t(decision === "approve" ? "orgsTab.joinApproved" : "orgsTab.joinDenied", {
          person,
        }),
      });
      if (decision === "approve") onApproved();
    } catch (e) {
      refused(e);
    }
    // A refused decision too: another administrator may have decided the request already.
    await load();
    setDeciding(null);
  };

  if (requests === null) return null;
  const heading = (
    <Text fw={600} fz="sm">
      {t("orgsTab.joinRequestsHeading")}
    </Text>
  );
  if (requests.length === 0)
    return (
      <Stack gap="xs" data-testid={`org-join-requests-${orgId}`}>
        {heading}
        <EmptyState
          message={t("orgsTab.noJoinRequests")}
          actedOnElsewhere
          testId="org-join-requests-empty"
        />
      </Stack>
    );
  return (
    <Stack gap="xs" data-testid={`org-join-requests-${orgId}`}>
      {heading}
      <Text c="dimmed" fz="sm">
        {t("orgsTab.joinRequestsHelp")}
      </Text>
      <ListTable minWidth={360} testId="org-join-requests-list">
        <Table.Thead>
          <Table.Tr>
            <Table.Th>{t("orgsTab.colPerson")}</Table.Th>
            <Table.Th>{t("orgsTab.colRequested")}</Table.Th>
            <Table.Th>{t("orgsTab.colDecision")}</Table.Th>
          </Table.Tr>
        </Table.Thead>
        <Table.Tbody>
          {page.rows.map((request) => {
            const person = request.display_name ?? request.email ?? request.user_id;
            return (
              <Table.Tr key={request.id} data-testid={`org-join-request-${request.id}`}>
                <Table.Td style={{ overflowWrap: "anywhere" }}>
                  {person}
                  {request.email !== null && request.email !== person && (
                    <Text c="dimmed" fz="xs">
                      {request.email}
                    </Text>
                  )}
                  {!request.email_verified && (
                    <div>
                      <Badge
                        size="xs"
                        color="orange"
                        variant="light"
                        tt="none"
                        data-testid={`org-join-unverified-${request.id}`}
                      >
                        {t("orgsTab.emailNotVerified")}
                      </Badge>
                    </div>
                  )}
                </Table.Td>
                <Table.Td>
                  <RelativeTime value={request.requested_at} />
                </Table.Td>
                <Table.Td>
                  <Group gap="xs">
                    <Button
                      data-changes="true"
                      size="compact-xs"
                      aria-label={t("orgsTab.approveJoin", { person })}
                      disabled={deciding !== null}
                      onClick={() => void decide(request, "approve")}
                      data-testid={`org-join-approve-${request.id}`}
                    >
                      {t("orgsTab.approveButton")}
                    </Button>
                    <Button
                      data-changes="true"
                      size="compact-xs"
                      variant="default"
                      aria-label={t("orgsTab.denyJoin", { person })}
                      disabled={deciding !== null}
                      onClick={() => void decide(request, "deny")}
                      data-testid={`org-join-deny-${request.id}`}
                    >
                      {t("orgsTab.denyButton")}
                    </Button>
                  </Group>
                </Table.Td>
              </Table.Tr>
            );
          })}
        </Table.Tbody>
      </ListTable>
      <ListPager state={page.state} />
    </Stack>
  );
}
