// Copyright (c) 2026 Kenneth Stott
// Canary: a294b9ca-6524-4b26-9184-92d2b43b85a1
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Alert, Text } from "@mantine/core";
import { fetchRelationshipRepeats, type RelationshipRepeats as Read } from "../../api/contextViews";
import type { Relationship } from "../../types/admin";

/**
 * REQ-1652 (amended 2026-11-06): the side a relationship declares as its one side holds values more
 * than once: which column, how many values, never which, and what to do. Nothing where it repeats
 * none. Read again whenever what it joins, its cardinality or its kind changes, so a correction
 * shows at once.
 */
export function RelationshipRepeats({ rel: r }: { rel: Relationship }) {
  const { t } = useTranslation();
  const id = String(r.id);
  const asked = JSON.stringify([
    id,
    r.cardinality,
    r.relationKind,
    r.sourceTableId,
    r.sourceColumn,
    r.targetTableId,
    r.targetColumn,
    r.viaTableId,
  ]);
  // What was read, and of what: an answer about another relationship, or this one before it was
  // changed, is never shown.
  const [held, setHeld] = useState<{ asked: string; read?: Read; problem?: string } | null>(null);
  useEffect(() => {
    let live = true;
    fetchRelationshipRepeats(id).then(
      (read) => live && setHeld({ asked, read }),
      (e: unknown) =>
        live && setHeld({ asked, problem: e instanceof Error ? e.message : String(e) }),
    );
    return () => {
      live = false;
    };
  }, [id, asked]);
  if (held === null || held.asked !== asked) return null;
  if (held.read === undefined)
    return (
      <Text fz="sm" c="red" data-testid="relationship-repeats-problem">
        {held.problem}
      </Text>
    );
  const { repeats, unread } = held.read;
  return (
    <>
      {repeats.length > 0 && (
        <Alert color="yellow" p="xs" data-testid="relationship-repeats">
          {repeats.map(({ end, count }) => (
            <Text key={end} fz="sm" data-testid={`relationship-repeats-${end}`}>
              {t("relationshipRow.oneSideRepeats", {
                column:
                  end === "source"
                    ? `${r.sourceTableName}.${r.sourceColumn}`
                    : `${r.targetTableName}.${r.targetColumn}`,
                count,
              })}
            </Text>
          ))}
          <Text fz="sm">{t("relationshipRow.oneSideRepeatsFix")}</Text>
        </Alert>
      )}
      {unread > 0 && (
        <Text fz="sm" c="dimmed" data-testid="relationship-repeats-unread">
          {t("relationshipRow.oneSideUnread")}
        </Text>
      )}
    </>
  );
}
