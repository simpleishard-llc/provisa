// Copyright (c) 2026 Kenneth Stott
// Canary: 5b7b5561-5176-4926-8c7f-8e755fd39eb6
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useEffect, useState } from "react";
import { Trans, useTranslation } from "react-i18next";
import { Alert, Loader, Stack, Text } from "@mantine/core";
import type { Role } from "../../types/auth";
import { fetchRoleEffective } from "../../api/roleRights";
import { DetailFields } from "../../components/detail/DetailFields";
import { EntityLink } from "../../components/EntityLink";
import { TagControl } from "../../components/TagControl";
import { CapabilityNames } from "./CapabilityNames";
import { LlmBudgetRead } from "./LlmBudget";

/**
 * Every value of a role, read-only, under the labels its form gives them. An empty value is
 * shown as such, never left out; a role that lists no domain says what that means, as its row
 * does.
 */
export function RoleRead({ role: r }: { role: Role }) {
  const { t } = useTranslation();
  const list = (values: readonly string[] | undefined) =>
    values && values.length > 0 ? values.join(", ") : null;
  const domain = (d: string) => (d === "*" ? t("securityPage.allDomains") : d);
  const sessionVars = r.sessionVars ?? [];
  return (
    <div className="detail-groups" data-testid={`role-read-${r.id}`}>
      <DetailFields
        testId="role-read-fields"
        fields={[
          { label: t("securityPage.roleId"), value: r.id },
          // REQ-2080: what the role is for.
          { label: t("securityPage.roleDescription"), value: r.description },
          {
            label: t("securityPage.capabilities"),
            value:
              r.capabilities.length > 0 ? (
                <CapabilityNames capabilities={r.capabilities} regions={r.residencyValues} />
              ) : null,
          },
          {
            label: t("securityPage.parentRole"),
            value: list(r.parents),
            testId: `role-parent-${r.id}`,
          },
          // REQ-2155: Provisa's own, extended with child roles and never edited. Said only of one.
          ...(r.standard
            ? [
                {
                  label: t("securityPage.standardRole"),
                  value: t("securityPage.standardRoleNote"),
                  testId: `role-standard-${r.id}`,
                },
              ]
            : []),
          {
            // REQ-1682: the role's own constant session values, one to a line.
            label: t("roleSessionValues.label"),
            value:
              sessionVars.length > 0
                ? sessionVars.map((v) => (
                    <span key={v.name} className="role-session-value">
                      <code>{v.name}</code> = {v.value}
                    </span>
                  ))
                : null,
            testId: `role-session-values-${r.id}`,
          },
          // REQ-2208: the role carries tags as the model's objects do.
          {
            label: t("securityPage.tags"),
            value: <TagControl objectType="role" roleId={r.id} />,
          },
        ]}
      />
      <RoleReach role={r} domain={domain} />
      <Text fw={700} c="dimmed" fz="0.75rem" tt="uppercase" mb="xs">
        {t("securityPage.limitsHeading")}
      </Text>
      <DetailFields
        testId="role-read-limits"
        fields={[
          {
            label: t("securityPage.rateReqPerSec"),
            value: r.rateLimit?.requestsPerSecond,
          },
          {
            label: t("securityPage.maxQueryComplexity"),
            value: r.rateLimit?.maxQueryComplexity,
          },
          { label: t("securityPage.maxQueryTimeMs"), value: r.rateLimit?.maxQueryTimeMs },
          {
            // REQ-2077: a grant of the role unused this long is removed.
            label: t("securityPage.inactivityDays"),
            value: r.inactivityDays ?? t("securityPage.inactivityNever"),
            testId: `role-inactivity-${r.id}`,
          },
        ]}
      />
      <LlmBudgetRead role={r} />
    </div>
  );
}

/** One column whose restriction names the role or a role it inherits from. */
interface RestrictedColumn {
  tableId: number;
  table: string;
  column: string;
  /** The role of the chain the restriction names. */
  role: string;
}

/**
 * REQ-2365: the role's read constraints together -- its domains, then each column whose restriction
 * names the role or a role it inherits from (its effective rights' granted_by; a column the
 * restriction does not name, or an unrestricted one, has none). Columns are listed as far as the
 * effective rights answer them: the tables the role reaches.
 */
function RoleReach({ role: r, domain }: { role: Role; domain: (d: string) => string }) {
  const { t } = useTranslation();
  const [read, setRead] = useState<{ columns: RestrictedColumn[] | null; error: string | null }>({
    columns: null,
    error: null,
  });
  useEffect(() => {
    let live = true;
    fetchRoleEffective(r.id).then(
      (view) =>
        live &&
        setRead({
          columns: view.data.flatMap((tb) =>
            tb.columns.flatMap((c) =>
              c.granted_by === null
                ? []
                : [{ tableId: tb.table_id, table: tb.name, column: c.name, role: c.granted_by }],
            ),
          ),
          error: null,
        }),
      (e: unknown) =>
        live && setRead({ columns: null, error: e instanceof Error ? e.message : String(e) }),
    );
    return () => {
      live = false;
    };
  }, [r.id]);
  const restricted = read.error ? (
    <Alert color="red" p={4} data-testid={`role-reach-error-${r.id}`}>
      {t("securityPage.reachError", { reason: read.error })}
    </Alert>
  ) : read.columns === null ? (
    <Loader size="xs" data-testid={`role-reach-loading-${r.id}`} />
  ) : read.columns.length === 0 ? null : (
    <Stack gap={2}>
      {read.columns.map((c) => (
        <span
          key={`${c.tableId}.${c.column}`}
          data-testid={`role-restricted-${c.tableId}-${c.column}`}
        >
          <Trans
            i18nKey="securityPage.restrictedColumn"
            values={{ column: `${c.table}.${c.column}`, role: c.role }}
            components={{
              column: (
                <EntityLink kind="column" id={c.column} table={c.tableId}>
                  {c.column}
                </EntityLink>
              ),
              role: (
                <EntityLink kind="role" id={c.role}>
                  {c.role}
                </EntityLink>
              ),
            }}
          />
        </span>
      ))}
    </Stack>
  );
  return (
    <>
      <Text fw={700} c="dimmed" fz="0.75rem" tt="uppercase" mb="xs">
        {t("securityPage.reachHeading")}
      </Text>
      <DetailFields
        testId="role-read-reach"
        fields={[
          {
            label: t("securityPage.domainAccess"),
            value:
              r.domain_access.length > 0
                ? r.domain_access.map(domain).join(", ")
                : t("securityPage.noDomains"),
          },
          {
            label: t("securityPage.restrictedColumns"),
            value: restricted,
            testId: `role-restricted-columns-${r.id}`,
          },
        ]}
      />
    </>
  );
}
