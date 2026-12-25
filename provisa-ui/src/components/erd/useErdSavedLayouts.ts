// Copyright (c) 2026 Kenneth Stott
// Canary: 83e18cc4-bfa6-439a-ad29-e26bcd2c2550
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2189: an ERD's saved layouts -- the ones kept, the one shown (named by the link's ?layout=,
// null for Automatic), whether it is edited since it was loaded or saved, the tables new since its
// save, and Save, Save as and Delete -- read the same by every ERD that offers the Layout menu.

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  deleteErdLayout,
  fetchErdLayout,
  fetchErdLayouts,
  saveErdLayout,
  type SavedLayout,
  type SavedLayoutName,
} from "../../api/erdLayouts";
import type { ListedTable } from "../../types/admin";
import {
  arrangementOf,
  layoutFocus,
  newSinceSaved,
  sameFocus,
  type ErdPlaces,
} from "./erd-saved-layout";
import { useErdView } from "./useErdView";

export function useErdSavedLayouts({
  tables,
  tablesLoading,
  shownDomains,
  filter,
  boxed,
}: {
  tables: ListedTable[];
  tablesLoading: boolean;
  /** The domains drawn; null, every one. */
  shownDomains: Set<string> | null;
  /** Narrows the tables placed to those drawn (the ERD's own filter); kept stable by the caller. */
  filter: (placed: ListedTable[]) => ListedTable[];
  /** REQ-2459: the tables drawn in an entity's box; kept stable by the caller. */
  boxed: ReadonlySet<number>;
}) {
  const { t } = useTranslation();
  const { focus, layout, setLayout, takeFocus } = useErdView();
  const [layouts, setLayouts] = useState<SavedLayoutName[]>([]);
  const [loaded, setLoaded] = useState<SavedLayout | null>(null);
  const [edited, setEdited] = useState(false);
  const [placed, setPlaced] = useState<Set<number>>(new Set());
  const [layoutError, setLayoutError] = useState<string | null>(null);
  const placesRef = useRef<(() => ErdPlaces | null) | null>(null);
  const shown = layout !== null && loaded?.name === layout ? loaded : null;
  useEffect(() => {
    fetchErdLayouts().then(
      (answer) => setLayouts(answer.layouts),
      (error: Error) => setLayoutError(error.message),
    );
  }, []);
  const [asked, setAsked] = useState<string | null>(null);
  if (layout !== asked) {
    setAsked(layout);
    setEdited(false);
    setPlaced(new Set());
    setLayoutError(null);
  }
  useEffect(() => {
    if (layout === null || layout === loaded?.name) return;
    fetchErdLayout(layout).then(
      (answer) => setLoaded(answer),
      (error: Error) => setLayoutError(error.message),
    );
  }, [layout, loaded]);
  // A layout's selection is its focus: it takes the link's place once the layout and the tables
  // it names are in hand.
  const [focused, setFocused] = useState<SavedLayout | null>(null);
  if (shown !== null && shown !== focused && !tablesLoading) setFocused(shown);
  const latest = useRef({ tables, takeFocus });
  useEffect(() => {
    latest.current = { tables, takeFocus };
  });
  // Only while the link names that layout: a Save as sets the saved layout before the link follows,
  // and a write made then would carry the old name back into the link.
  useEffect(() => {
    if (focused !== null && focused.name === layout) {
      latest.current.takeFocus(layoutFocus(focused, latest.current.tables));
    }
  }, [focused, layout]);
  const unsaved =
    edited ||
    (shown !== null && shown === focused && !sameFocus(focus, layoutFocus(shown, tables)));
  const waiting = useMemo(
    () =>
      shown === null
        ? []
        : newSinceSaved(shown, tables, shownDomains, boxed).filter((tb) => !placed.has(tb.id)),
    [shown, tables, shownDomains, boxed, placed],
  );
  const drawn = useMemo(() => {
    const held = new Set(waiting.map((tb) => tb.id));
    return filter(held.size === 0 ? tables : tables.filter((tb) => !held.has(tb.id)));
  }, [tables, waiting, filter]);
  /** The arrangement is edited: an option set, a node moved, a domain collapsed. */
  const arrange = useCallback(() => setEdited(true), []);
  /** A table new since the save is placed, which edits the layout. */
  const place = useCallback((id: number) => {
    setPlaced((before) => new Set([...before, id]));
    setEdited(true);
  }, []);

  const save = async (name: string): Promise<boolean> => {
    const places = placesRef.current?.() ?? null;
    if (places === null) {
      setLayoutError(t("erdLayouts.notDrawn"));
      return false;
    }
    const members = drawn.filter((d) => shownDomains === null || shownDomains.has(d.domainId));
    try {
      const saved = await saveErdLayout(name, arrangementOf(places, focus, members, shown));
      setLayouts((await fetchErdLayouts()).layouts);
      setEdited(false);
      setPlaced(new Set());
      setLayoutError(null);
      if (name !== layout) {
        // The router renders the new link apart from these updates. Holding the saved layout here
        // while the link still names the old one made the fetch below load the old layout again,
        // and its focus wrote the old name back into the link. The link follows; the layout
        // loads under its own name.
        setLayout(name);
      } else {
        setLoaded(saved);
        setFocused(saved);
      }
      return true;
    } catch (error) {
      setLayoutError((error as Error).message);
      return false;
    }
  };
  const remove = async (name: string): Promise<boolean> => {
    try {
      await deleteErdLayout(name);
      setLayouts((await fetchErdLayouts()).layouts);
      setLoaded(null);
      setLayout(null);
      return true;
    } catch (error) {
      setLayoutError((error as Error).message);
      return false;
    }
  };

  return {
    layout,
    /** The layout shown, once loaded; null for Automatic. */
    shown,
    unsaved,
    layoutError,
    placesRef,
    waiting,
    drawn,
    arrange,
    place,
    /** ErdLayoutMenu's props. */
    menu: {
      layouts,
      current: layout,
      unsaved,
      onChoose: setLayout,
      onSave: save,
      onDelete: remove,
    },
  };
}
