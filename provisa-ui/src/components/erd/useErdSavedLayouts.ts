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
import type { ErdDiagramState } from "../../api/erdLayouts";
import type { EntityTables } from "../../api/entities";
import type { ListedTable } from "../../types/admin";
import { entityByTable } from "./erd-entities";
import {
  arrangementOf,
  diagramStateOf,
  layoutFocus,
  newSinceSaved,
  sameFocus,
  type DiagramSettings,
  type ErdPlaces,
  type StandingLayout,
} from "./erd-saved-layout";
import { useErdView } from "./useErdView";

export function useErdSavedLayouts({
  tables,
  tablesLoading,
  shownDomains,
  filter,
  entities,
  opened,
  pressed,
}: {
  tables: ListedTable[];
  tablesLoading: boolean;
  /** The domains drawn; null, every one. */
  shownDomains: Set<string> | null;
  /** Narrows the tables placed to those drawn (the ERD's own filter); kept stable by the caller. */
  filter: (placed: ListedTable[]) => ListedTable[];
  /** REQ-2459: what each table is to the entities, while the view drawn is Entities; null in Tables. */
  entities: EntityTables | null;
  /** REQ-2425: the diagram favorite opened (useErdFavorite), which stands in a layout's place. */
  opened: ErdDiagramState | null;
  /** It was pressed in Favorites: its focus, filter and panel take the link's place. */
  pressed: boolean;
}) {
  const { t } = useTranslation();
  const { focus, layout, setLayout, takeFocus, takeDiagram } = useErdView();
  const [layouts, setLayouts] = useState<SavedLayoutName[]>([]);
  const [loaded, setLoaded] = useState<SavedLayout | null>(null);
  const [edited, setEdited] = useState(false);
  const [placed, setPlaced] = useState<Set<number>>(new Set());
  const [layoutError, setLayoutError] = useState<string | null>(null);
  const placesRef = useRef<(() => ErdPlaces | null) | null>(null);
  const named = layout !== null && loaded?.name === layout ? loaded : null;
  const shown: StandingLayout | null = opened ?? named;
  useEffect(() => {
    fetchErdLayouts().then(
      (answer) => setLayouts(answer.layouts),
      (error: Error) => setLayoutError(error.message),
    );
  }, []);
  const [asked, setAsked] = useState<{ layout: string | null; opened: ErdDiagramState | null }>({
    layout: null,
    opened: null,
  });
  if (layout !== asked.layout || opened !== asked.opened) {
    setAsked({ layout, opened });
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
  const [focused, setFocused] = useState<StandingLayout | null>(null);
  if (shown !== null && shown !== focused && !tablesLoading) setFocused(shown);
  const latest = useRef({ tables, takeFocus, takeDiagram });
  useEffect(() => {
    latest.current = { tables, takeFocus, takeDiagram };
  });
  // Only while the link names that layout: a Save as sets the saved layout before the link follows,
  // and a write made then would carry the old name back into the link.
  useEffect(() => {
    if (focused === null) return;
    const held = layoutFocus(focused, latest.current.tables);
    if (focused === opened) {
      if (pressed) latest.current.takeDiagram(held, opened);
    } else if (focused === loaded && loaded?.name === layout) latest.current.takeFocus(held);
  }, [focused, layout, opened, pressed, loaded]);
  const unsaved =
    edited ||
    // A favorite is a copy: no saved layout holds what it shows.
    opened !== null ||
    (shown !== null && shown === focused && !sameFocus(focus, layoutFocus(shown, tables)));
  /** REQ-2459: the entity each table is drawn in the box of. */
  const boxOf = useMemo(
    () => (entities === null ? new Map<number, string>() : entityByTable(entities)),
    [entities],
  );
  const boxed = useMemo(
    () => new Set([...boxOf.keys(), ...(entities === null ? [] : entities.views)]),
    [boxOf, entities],
  );
  const waiting = useMemo(
    () =>
      shown === null
        ? []
        : filter(newSinceSaved(shown, tables, shownDomains, boxed)).filter(
            (tb) => !placed.has(tb.id),
          ),
    [shown, tables, shownDomains, boxed, placed, filter],
  );
  const drawn = useMemo(() => {
    const held = new Set(waiting.map((tb) => tb.id));
    return filter(held.size === 0 ? tables : tables.filter((tb) => !held.has(tb.id)));
  }, [tables, waiting, filter]);
  /** The arrangement is edited: an option set, a node moved, a domain collapsed. */
  const arrange = useCallback(() => setEdited(true), []);
  // The canvas holds the places: the page is drawn again when they changed, so that what reads them
  // (the Favorites star) reads the diagram as it now stands.
  const [, setPlacedAt] = useState(0);
  const onPlaces = useCallback(() => setPlacedAt((n) => n + 1), []);
  /** A table new since the save is placed, which edits the layout. */
  const place = useCallback((id: number) => {
    setPlaced((before) => new Set([...before, id]));
    setEdited(true);
  }, []);

  /** The tables of the domains shown that are drawn: what a save holds. */
  const members = () => drawn.filter((d) => shownDomains === null || shownDomains.has(d.domainId));
  /** The diagram as it stands, for a favorite (REQ-2425); null while it is not drawn. */
  const diagramState = (settings: DiagramSettings): ErdDiagramState | null => {
    const places = placesRef.current?.() ?? null;
    if (places === null) return null;
    return diagramStateOf(places, focus, members(), shown, tables, boxOf, settings);
  };
  const save = async (name: string): Promise<boolean> => {
    const places = placesRef.current?.() ?? null;
    if (places === null) {
      setLayoutError(t("erdLayouts.notDrawn"));
      return false;
    }
    try {
      const saved = await saveErdLayout(name, arrangementOf(places, focus, members(), shown));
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
    /** The layout or favorite shown, once loaded; null for Automatic. */
    shown,
    unsaved,
    layoutError,
    placesRef,
    waiting,
    drawn,
    arrange,
    onPlaces,
    place,
    diagramState,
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
