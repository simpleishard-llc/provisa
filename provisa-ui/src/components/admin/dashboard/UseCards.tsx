// Copyright (c) 2026 Kenneth Stott
// Canary: 6e2c9b47-0d8f-4a13-b5e6-c4a7f1d9e382
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2428 (4): how the org is used over the chosen period. Queries with a per-hour bar chart and
// the change from the prior period; the cache hit rate with its change and the most-missed query;
// the 95th-percentile query time with its change and the slowest source. A measure the period has
// no data for says so; it is never shown as 0.

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Box, SimpleGrid, Stack, Text, Title } from "@mantine/core";
import {
  fetchAuditedStatement,
  fetchDashboardUsage,
  type DashboardPeriod,
  type DashboardUsage,
} from "../../../api/admin";
import { useAuth } from "../../../context/AuthContext";
import { minuteTime } from "../../timeWords";
import { StatCard } from "./StatCard";
import { judge, type Change, type GoodWhen } from "./change";

type T = (key: string, opts?: Record<string, unknown>) => string;

/** A count's or a time's change from the prior period, as a percentage of the prior figure. None
 *  when the period itself has no figure: there is nothing to compare. */
function relativeChange(
  current: number | null,
  prior: number | null,
  goodWhen: GoodWhen,
  t: T,
  period: DashboardPeriod,
): Change | undefined {
  if (current === null) return undefined;
  if (prior === null || prior === 0) {
    return {
      text: t("adminDashboard.noPrior", { period: t(`adminDashboard.period.${period}`) }),
      good: null,
    };
  }
  const pct = Math.round(((current - prior) / prior) * 100);
  return {
    text: t("adminDashboard.changePct", {
      change: `${pct > 0 ? "+" : ""}${pct}`,
      period: t(`adminDashboard.period.${period}`),
    }),
    good: judge(pct, goodWhen),
  };
}

/** A rate's change from the prior period, in percentage points. None when the period itself has
 *  no rate. */
function pointsChange(
  current: number | null,
  prior: number | null,
  t: T,
  period: DashboardPeriod,
): Change | undefined {
  if (current === null) return undefined;
  if (prior === null) {
    return {
      text: t("adminDashboard.noPrior", { period: t(`adminDashboard.period.${period}`) }),
      good: null,
    };
  }
  const points = Math.round((current - prior) * 1000) / 10;
  return {
    text: t("adminDashboard.changePoints", {
      change: `${points > 0 ? "+" : ""}${points.toFixed(1)}`,
      period: t(`adminDashboard.period.${period}`),
    }),
    good: judge(points, "up"),
  };
}

function HourBars({ hours }: { hours: DashboardUsage["queries"]["per_hour"] }) {
  const { t, i18n } = useTranslation();
  const most = Math.max(...hours.map((h) => h.count));
  return (
    <Box
      role="img"
      aria-label={t("adminDashboard.perHourLabel")}
      data-testid="use-queries-bars"
      data-bars={hours.length}
      style={{
        display: "flex",
        alignItems: "flex-end",
        gap: hours.length > 48 ? 0 : 1,
        height: 40,
      }}
    >
      {hours.map((h) => (
        <Box
          key={h.hour}
          title={t("adminDashboard.perHourBar", {
            count: h.count,
            hour: minuteTime(h.hour, i18n.language),
          })}
          style={{
            flex: 1,
            minWidth: 0,
            height: most === 0 ? 0 : `${Math.max((h.count / most) * 100, h.count > 0 ? 4 : 0)}%`,
            background: "var(--mantine-color-blue-6)",
          }}
        />
      ))}
    </Box>
  );
}

/** The statement that missed the cache most often: its text, to a viewer the audit log tells it
 *  to (view_governance, served every column it read: REQ-1910, REQ-2152), else its hash. */
function MostMissed({ missed }: { missed: NonNullable<DashboardUsage["cache"]["most_missed"]> }) {
  const { t } = useTranslation();
  const { capabilities } = useAuth();
  const readsText = capabilities.includes("view_governance");
  const [read, setRead] = useState<{ id: number; text: string | null } | null>(null);
  const [failure, setFailure] = useState<{ error: unknown } | null>(null);

  useEffect(() => {
    if (!readsText) return;
    let current = true;
    fetchAuditedStatement(missed.audit_id).then(
      (text) => {
        if (current) setRead({ id: missed.audit_id, text });
      },
      (error: unknown) => {
        if (!current) return;
        // 404 is the audit log's answer to a viewer it does not tell the text to (REQ-2152).
        if ((error as { status?: number }).status === 404)
          setRead({ id: missed.audit_id, text: null });
        else setFailure({ error });
      },
    );
    return () => {
      current = false;
    };
  }, [readsText, missed.audit_id]);

  if (failure !== null) throw failure.error;
  const text = read !== null && read.id === missed.audit_id ? read.text : null;
  return (
    <Text fz="sm" c="dimmed" lineClamp={2} data-testid="use-cache-most-missed">
      {t("adminDashboard.mostMissed", {
        hash: text ?? missed.query_hash.slice(0, 12),
        count: missed.misses,
      })}
    </Text>
  );
}

function ms(value: number): string {
  return `${Math.round(value).toLocaleString()} ms`;
}

export function UseCards({ period }: { period: DashboardPeriod }) {
  const { t } = useTranslation();
  const [read, setRead] = useState<{
    period: DashboardPeriod;
    usage: DashboardUsage | "audit_log_off";
  } | null>(null);
  const [failure, setFailure] = useState<{ error: unknown } | null>(null);

  useEffect(() => {
    let current = true;
    fetchDashboardUsage(period).then(
      (usage) => {
        if (current) setRead({ period, usage });
      },
      (error: unknown) => {
        if (current) setFailure({ error });
      },
    );
    return () => {
      current = false;
    };
  }, [period]);

  // A failed read goes to the page's error boundary, never shown as an empty period.
  if (failure !== null) throw failure.error;

  const usage = read !== null && read.period === period ? read.usage : null;
  return (
    <Stack gap="sm" data-testid="dashboard-use">
      <Title order={3}>{t("adminDashboard.use")}</Title>
      {usage === null ? (
        <Text c="dimmed">{t("adminDashboard.loadingUse")}</Text>
      ) : usage === "audit_log_off" ? (
        <Text c="dimmed" data-testid="use-audit-log-off">
          {t("adminDashboard.auditLogOff")}
        </Text>
      ) : (
        <SimpleGrid cols={{ base: 1, sm: 3 }} spacing="md">
          <StatCard
            label={t("adminDashboard.queries")}
            figure={usage.queries.count.toLocaleString()}
            to="/admin/observability"
            testId="use-queries"
            change={relativeChange(usage.queries.count, usage.queries.prior_count, "up", t, period)}
          >
            <HourBars hours={usage.queries.per_hour} />
          </StatCard>
          <StatCard
            label={t("adminDashboard.cacheHitRate")}
            figure={
              usage.cache.hit_rate === null
                ? t("adminDashboard.noData")
                : `${(usage.cache.hit_rate * 100).toFixed(1)}%`
            }
            to="/admin/cache"
            testId="use-cache"
            change={pointsChange(usage.cache.hit_rate, usage.cache.prior_hit_rate, t, period)}
          >
            {usage.cache.most_missed && <MostMissed missed={usage.cache.most_missed} />}
          </StatCard>
          <StatCard
            label={t("adminDashboard.p95")}
            figure={
              usage.latency.p95_ms === null ? t("adminDashboard.noData") : ms(usage.latency.p95_ms)
            }
            to="/admin/observability"
            testId="use-p95"
            change={relativeChange(
              usage.latency.p95_ms,
              usage.latency.prior_p95_ms,
              "down",
              t,
              period,
            )}
          >
            {usage.latency.slowest_source && (
              <Text fz="sm" c="dimmed" data-testid="use-p95-slowest">
                {t("adminDashboard.slowestSource", {
                  source: usage.latency.slowest_source.source,
                  time: ms(usage.latency.slowest_source.p95_ms),
                })}
              </Text>
            )}
          </StatCard>
        </SimpleGrid>
      )}
    </Stack>
  );
}
