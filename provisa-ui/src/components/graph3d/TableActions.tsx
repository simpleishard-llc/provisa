// A table node's actions in the graph's detail panel: Open in ERD, and for a view (REQ-2174,
// amended 2026-12-17, VIEWS IN GRAPHS) its Lineage, the statement reading it whole (REQ-1160).

import { Button } from "@mantine/core";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import type { GraphNode } from "./graphModel";
import { erdHref, lineageHref } from "./nodeHref";

export function TableActions({ node, testId }: { node: GraphNode; testId: string }) {
  const { t } = useTranslation();
  return (
    <>
      <Button
        size="xs"
        variant="default"
        component={Link}
        to={erdHref(node)}
        data-testid={`${testId}-open-in-erd`}
      >
        {t("graph3d.openInErd")}
      </Button>
      {node.view !== undefined && (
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
