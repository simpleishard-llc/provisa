// Copyright (c) 2026 Kenneth Stott
// Canary: 1f7b3e95-6c2a-4d81-9e04-b8a5d3c6f210
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2428 (3): one card per count of the model (sources, domains, tables, views with how many are
// materialized, relationships, roles, row-security rules), each linking to its page.

import { useTranslation } from "react-i18next";
import { SimpleGrid, Stack, Text, Title } from "@mantine/core";
import { StatCard } from "./StatCard";

/** The model's counts, as the dashboard reads them from the model's own queries. */
export interface ModelCounts {
  sources: number;
  domains: number;
  tables: number;
  views: number;
  materializedViews: number;
  relationships: number;
  roles: number;
  rlsRules: number;
}

/** Each card: its count, its label's key, the page it leads to and its test id. */
const CARDS: { count: keyof ModelCounts; label: string; to: string; id: string }[] = [
  { count: "sources", label: "adminDashboard.sources", to: "/sources", id: "Sources" },
  { count: "domains", label: "adminDashboard.domains", to: "/admin/domains", id: "Domains" },
  { count: "tables", label: "adminDashboard.tables", to: "/tables", id: "Tables" },
  { count: "views", label: "adminDashboard.views", to: "/views", id: "Views" },
  {
    count: "relationships",
    label: "adminDashboard.relationships",
    to: "/relationships",
    id: "Relationships",
  },
  { count: "roles", label: "adminDashboard.roles", to: "/security/roles", id: "Roles" },
  { count: "rlsRules", label: "adminDashboard.rlsRules", to: "/security/rls", id: "RLS Rules" },
];

export function ModelCards({ counts }: { counts: ModelCounts }) {
  const { t } = useTranslation();
  return (
    <Stack gap="sm" data-testid="dashboard-model">
      <Title order={3}>{t("adminDashboard.model")}</Title>
      <SimpleGrid cols={{ base: 2, sm: 4, lg: 7 }} spacing="md">
        {CARDS.map((card) => (
          <StatCard
            key={card.id}
            label={t(card.label)}
            figure={counts[card.count].toLocaleString()}
            to={card.to}
            testId={`stat-card-${card.id}`}
          >
            {card.count === "views" && (
              <Text fz="sm" c="dimmed" data-testid="stat-card-Views-materialized">
                {t("adminDashboard.materialized", { count: counts.materializedViews })}
              </Text>
            )}
          </StatCard>
        ))}
      </SimpleGrid>
    </Stack>
  );
}
