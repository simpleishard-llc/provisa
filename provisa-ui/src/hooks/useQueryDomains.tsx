// Copyright (c) 2026 Kenneth Stott
// Canary: f3cd371a-00c6-4db7-9c5a-2ae2219973d0
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button, Group, Text } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { useDomainFilter } from "../context/DomainFilterContext";
import { uuid } from "../lib/uuid";
import { outsideSelection, selectionNarrows, type NamedObject } from "../lib/queryNames/names";

/** How long the message naming the domains brought in stays: long enough to press Undo. */
const BROUGHT_TOAST_MS = 10000;

/** A query handed to the page: which hand-off it is, and what it names; null while the model its
 * names are looked up in is being read. */
export interface HandedNames {
  seq: number;
  names: readonly NamedObject[] | null;
}

/**
 * REQ-2376 (amended 2026-12-23): a query opened in an Explore page from somewhere else brings its
 * domains into the navbar's selection, once per hand-off, with a message naming them and an Undo.
 * Every Explore page a query is handed to calls this with what the query names; one a person types
 * never comes here. Answers the last hand-off dealt with, for a page that must not act on the query
 * before the selection it runs under is in place.
 */
export function useBringDomains(handed: HandedNames | null): number | null {
  const { t } = useTranslation();
  const { domains, checkedDomains, domainsEnabled, domainsPending, bringDomains } =
    useDomainFilter();
  const applied = useRef<number | null>(null);
  const [dealtWith, setDealtWith] = useState<number | null>(null);
  useEffect(() => {
    if (handed === null || handed.names === null || applied.current === handed.seq) return;
    // Until the selection is restored there is none to add to.
    if (domainsPending) return;
    applied.current = handed.seq;
    const outside = outsideSelection(handed.names, { domains, checkedDomains, domainsEnabled });
    const ids = [...new Set(outside.flatMap((n) => n.domains))];
    if (ids.length > 0) {
      const undo = bringDomains(ids);
      const id = uuid();
      notifications.show({
        id,
        autoClose: BROUGHT_TOAST_MS,
        message: (
          <Group gap="sm" justify="space-between" wrap="nowrap" data-testid="domains-brought">
            <Text size="sm">{t("queryDomains.brought", { domains: ids.join(", ") })}</Text>
            <Button
              size="compact-sm"
              variant="light"
              style={{ flexShrink: 0 }}
              data-testid="domains-brought-undo"
              onClick={() => {
                undo();
                notifications.hide(id);
              }}
            >
              {t("queryDomains.undo")}
            </Button>
          </Group>
        ),
      });
    }
    // eslint-disable-next-line react-hooks/set-state-in-effect -- says the hand-off is dealt with in the same commit as the selection it changed
    setDealtWith(handed.seq);
  }, [handed, domains, checkedDomains, domainsEnabled, domainsPending, bringDomains, t]);
  return dealtWith;
}

/** Whether the selection leaves any domain out, so a query may name one outside it. */
export function useSelectionNarrows(): boolean {
  const { domains, checkedDomains, domainsEnabled } = useDomainFilter();
  return selectionNarrows({ domains, checkedDomains, domainsEnabled });
}

/** Those of ``names`` outside the navbar's selection. */
export function useOutsideNames(names: readonly NamedObject[]): NamedObject[] {
  const { domains, checkedDomains, domainsEnabled } = useDomainFilter();
  return useMemo(
    () => outsideSelection(names, { domains, checkedDomains, domainsEnabled }),
    [names, domains, checkedDomains, domainsEnabled],
  );
}
