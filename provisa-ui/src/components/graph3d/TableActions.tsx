// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 806bc6cb-c884-4644-a794-7defebfd710e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A table node's actions in the graph's detail panel: Open in ERD, and for a view (REQ-2174,
// amended 2026-12-17, VIEWS IN GRAPHS) its Lineage, the statement reading it whole (REQ-1160).
// Neither is offered on the page it opens (REQ-2459, amended 2026-12-24).

import { Button } from "@mantine/core";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import type { GraphNode } from "./graphModel";
import { erdHref, lineageHref } from "./nodeHref";
import { useIsHere } from "./useIsHere";

export function TableActions({ node, testId }: { node: GraphNode; testId: string }) {
  const { t } = useTranslation();
  const isHere = useIsHere();
  return (
    <>
      {!isHere(erdHref(node)) && (
        <Button
          size="xs"
          variant="default"
          component={Link}
          to={erdHref(node)}
          data-testid={`${testId}-open-in-erd`}
        >
          {t("graph3d.openInErd")}
        </Button>
      )}
      {node.view !== undefined && !isHere(lineageHref(node.view)) && (
        <Button
          size="xs"
          variant="default"
          component={Link}
          to={lineageHref(node.view)}
          data-testid={`${testId}-lineage`}
        >
          {t("graph3d.lineage")}
        </Button>
      )}
    </>
  );
}
