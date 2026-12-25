// Copyright (c) 2026 Kenneth Stott
// Canary: 207cfbc3-612b-487c-9276-59557514b55f
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.

/* eslint-disable react-refresh/only-export-components -- context Provider + hook colocated by design */
import { createContext, useCallback, useContext, useRef, useState, useEffect } from "react";
import { useAuth } from "./AuthContext";
import { fetchSettings } from "../api/admin";
import { onModelReread } from "../apolloClient";
import {
  PRODUCT_DOMAIN_KEYS,
  ROLE_DOMAIN_KEYS,
  type DomainSelectionKeys,
} from "../lib/domainFilterKeys";
import { getStoredJson, setStored } from "../lib/browserStorage";
import { isInternalDomain } from "../lib/internalDomains";

interface DomainFilterContextValue {
  domains: string[];
  setDomains: (d: string[]) => void;
  /**
   * True when the server's domain mode could not be read. `domainsEnabled`, `checkedDomains` and
   * `checkedProductDomains` then throw that failure: a page shows it in its own place
   * (PageErrorBoundary), never a mode or a narrowing the server did not give. What stands outside
   * a page's boundary asks this before it reads them.
   */
  domainModeFailed: boolean;
  selectedDomain: string;
  setSelectedDomain: (d: string) => void;
  checkedDomains: Set<string>;
  toggleDomain: (id: string) => void;
  ensureDomainChecked: (id: string) => void;
  /**
   * REQ-2376 (amended 2026-12-23): add to the selection those of ``ids`` the roles read and it does
   * not hold, removing none. Answers the way back: called, it takes out exactly what was added.
   */
  bringDomains: (ids: readonly string[]) => () => void;
  /** REQ-2425: make `ids`, those of them the roles read, the whole selection (a favorite opened). */
  selectDomains: (ids: readonly string[]) => void;
  domainsEnabled: boolean;
  /**
   * True while the domains of the active roles are being read: the checked domains are not yet the
   * reader's, so a list narrowed by them is not yet the one the page shows (REQ-2277 rule 9).
   */
  domainsPending: boolean;
  /**
   * REQ-1659 (amended 2026-11-28): the Data Products page's domains -- those of the products it
   * lists, any domain the role does not reach included -- with their own checked set, kept apart
   * from the role's (PRODUCT_DOMAIN_KEYS says why).
   */
  productDomains: string[];
  setProductDomains: (d: string[]) => void;
  checkedProductDomains: Set<string>;
  toggleProductDomain: (id: string) => void;
  ensureProductDomainChecked: (id: string) => void;
  /** REQ-2368: whether the navbar's domain filter menu is open; a page opens it (the ERD over its
   * node cap) where the reader is asked to select fewer domains. */
  domainMenuOpen: boolean;
  setDomainMenuOpen: (open: boolean) => void;
}

// Pure merge of the persisted domain-filter state against the currently-available domains.
// A business domain that has appeared since the last visit (in `available`, absent from `known`)
// defaults to CHECKED -- so a just-created view's domain is visible without a reload. A business
// domain the user explicitly unchecked is in `known` but not `checked`, so it stays unchecked. With
// no persisted state (a first visit) every business domain is checked.
// REQ-2277 (amended 2026-12-18): a system domain (isInternalDomain) is never checked by default --
// not on a first visit, not when first seen, not when the stored selection is restored. It is
// checked only while it is one the user selected (`chosenSystem`).
// REQ-2281 (amended 2026-12-20, ENTITIES IS A DOMAIN YOU CAN VIEW, superseding REQ-2277's
// ENTITIES IS NEVER A SELECTION): entities is one of those system domains, checked only while the
// user selected it.
export function mergeCheckedDomains(
  available: string[],
  savedChecked: string[] | null,
  savedKnown: string[] | null,
  chosenSystem: readonly string[],
): Set<string> {
  const business = available.filter((d) => !isInternalDomain(d));
  const chosen = available.filter((d) => isInternalDomain(d) && chosenSystem.includes(d));
  if (!savedChecked || !savedKnown) return new Set([...business, ...chosen]);
  const restored = new Set(savedChecked.filter((d) => business.includes(d)));
  for (const d of business) if (!savedKnown.includes(d)) restored.add(d);
  for (const d of chosen) restored.add(d);
  return restored;
}

// Restore the persisted checked set against the available domains (mergeCheckedDomains). Both sets
// are saved as restored: saving only the known set made a new domain "known but not checked" on the
// next load, so it read as unchecked by the user and its tables vanished from every list.
export function restoreCheckedDomains(available: string[], keys: DomainSelectionKeys): Set<string> {
  const chosenSystem = getStoredJson<string[]>(keys.chosenSystem) ?? [];
  const merged = mergeCheckedDomains(
    available,
    getStoredJson(keys.checked),
    getStoredJson(keys.known),
    chosenSystem,
  );
  setStored(keys.known, JSON.stringify(available));
  setStored(keys.checked, JSON.stringify([...merged]));
  return merged;
}

/** Record whether the user selected the system domain ``id`` (REQ-2277, amended 2026-12-18). */
function rememberSystemChoice(keys: DomainSelectionKeys, id: string, chosen: boolean) {
  if (!isInternalDomain(id)) return;
  const held = getStoredJson<string[]>(keys.chosenSystem) ?? [];
  const next = chosen ? [...new Set([...held, id])] : held.filter((d) => d !== id);
  setStored(keys.chosenSystem, JSON.stringify(next));
}

const DomainFilterContext = createContext<DomainFilterContextValue>({
  domains: [],
  setDomains: () => {},
  domainModeFailed: false,
  selectedDomain: "all",
  setSelectedDomain: () => {},
  checkedDomains: new Set(),
  toggleDomain: () => {},
  ensureDomainChecked: () => {},
  bringDomains: () => () => {},
  selectDomains: () => {},
  domainsEnabled: true,
  domainsPending: false,
  productDomains: [],
  setProductDomains: () => {},
  checkedProductDomains: new Set(),
  domainMenuOpen: false,
  setDomainMenuOpen: () => {},
  toggleProductDomain: () => {},
  ensureProductDomainChecked: () => {},
});

function sameMembers(a: string[], b: string[]): boolean {
  return a.length === b.length && a.every((x) => b.includes(x));
}

/** One persisted selection: a toggle and a reveal over ``setChecked``, saved under ``keys``. */
function selectionActions(
  keys: DomainSelectionKeys,
  setDomains: (f: (prev: string[]) => string[]) => void,
  setChecked: (f: (prev: Set<string>) => Set<string>) => void,
) {
  function toggle(id: string) {
    setChecked((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      setStored(keys.checked, JSON.stringify([...next]));
      rememberSystemChoice(keys, id, next.has(id));
      return next;
    });
  }
  // Reveal a domain immediately -- used when the user creates an asset in a domain (e.g. a new
  // view) so it appears in the filtered lists without a reload. Adds it to the known + available
  // sets too.
  function ensure(id: string) {
    if (!id) return;
    rememberSystemChoice(keys, id, true);
    setDomains((prev) => (prev.includes(id) ? prev : [...prev, id]));
    setChecked((prev) => {
      if (prev.has(id)) return prev;
      const next = new Set(prev).add(id);
      setStored(keys.checked, JSON.stringify([...next]));
      return next;
    });
    const known = getStoredJson<string[]>(keys.known) ?? [];
    if (!known.includes(id)) setStored(keys.known, JSON.stringify([...known, id]));
  }
  // Add ``ids`` to the selection, and answer what takes the same ones out again.
  function bring(ids: readonly string[]): () => void {
    const change = (selected: boolean) => {
      for (const id of ids) rememberSystemChoice(keys, id, selected);
      setChecked((prev) => {
        const kept = [...prev].filter((d) => !ids.includes(d));
        const next = new Set(selected ? [...kept, ...ids] : kept);
        setStored(keys.checked, JSON.stringify([...next]));
        return next;
      });
    };
    change(true);
    return () => change(false);
  }
  // Make ``ids`` the whole selection among the domains ``offered``.
  function replace(offered: readonly string[], ids: readonly string[]) {
    const next = offered.filter((d) => ids.includes(d));
    for (const id of offered) rememberSystemChoice(keys, id, next.includes(id));
    setStored(keys.checked, JSON.stringify(next));
    setChecked(() => new Set(next));
  }
  return { toggle, ensure, bring, replace };
}

export function DomainFilterProvider({ children }: { children: React.ReactNode }) {
  const { selectedRoles } = useAuth();
  const [domains, setDomains] = useState<string[]>([]);
  const [selectedDomain, setSelectedDomain] = useState("all");
  const [checkedDomains, setCheckedDomains] = useState<Set<string>>(new Set());
  const [domainsEnabled, setDomainsEnabled] = useState(true);
  const [modeFailure, setModeFailure] = useState<{ error: unknown } | null>(null);
  const [productDomains, setProductDomainList] = useState<string[]>([]);
  const [checkedProductDomains, setCheckedProductDomains] = useState<Set<string>>(new Set());
  // The role set whose domains have been answered (or refused): until it is the current one, the
  // checked domains are still being restored.
  const [answeredFor, setAnsweredFor] = useState<string | null>(null);
  const [domainMenuOpen, setDomainMenuOpen] = useState(false);

  useEffect(() => {
    fetchSettings()
      .then((s) => setDomainsEnabled(s.naming.use_domains !== false))
      .catch((error: unknown) => setModeFailure({ error }));
  }, []);

  // REQ-1319: the filter spans EVERY active role, not `selectedRoles[0]`. Under "Role: All" the
  // user is acting as the union of their roles, and `capabilities` upstream is already that union —
  // but this effect read one arbitrary role, so a user holding analyst (pet-store, shelter) plus
  // org_admin (*) got analyst's two domains and lost meta and ops entirely. Which role won was an
  // accident of list order, so the same account showed different domains as its role set changed.
  // The union of what each active role reaches, which the server answers from its flattened
  // domain_access: its data domains and the system domains its capabilities hold (REQ-1132). Every
  // role is asked, a wildcard one too: `*` is every data domain, so it answers no system domain
  // another role in the set may hold.
  const roleIds = selectedRoles.map((r) => r.id).join(",");
  const namedDomains = [
    ...new Set(selectedRoles.flatMap((r) => r.domain_access).filter((d) => d !== "*")),
  ].join(",");
  const roleSetKey = `${roleIds}|${namedDomains}`;
  const domainsPending = selectedRoles.length > 0 && answeredFor !== roleSetKey;
  // #402: the server lists the domains the role reads a table in (REQ-1327), so a write changes
  // them: a domain gets its first table, or loses its last. They are asked again with everything
  // else the write made stale, and the checked set is restored against the answer, a new domain
  // checked. The domains in view stay as they are until it arrives.
  const [reread, setReread] = useState(0);
  useEffect(() => onModelReread(() => setReread((n) => n + 1)), []);
  // The domains an asset was revealed in (ensureDomainChecked) while these roles act: the server
  // lists none without a table, and asking again must not hide what the user just brought in.
  const revealed = useRef<{ roleSet: string; ids: Set<string> }>({ roleSet: "", ids: new Set() });
  useEffect(() => {
    if (selectedRoles.length === 0) return;
    let stale = false;
    if (revealed.current.roleSet !== roleSetKey)
      revealed.current = { roleSet: roleSetKey, ids: new Set() };
    Promise.all(
      selectedRoles.map(({ id }) =>
        fetch("/data/domains", { headers: { "X-Provisa-Role": id } }).then(
          (r) => r.json() as Promise<string[]>,
        ),
      ),
    )
      .then((answers) => {
        const served = answers.flat();
        if (!stale && served.length > 0) {
          const ids = [...new Set([...served, ...revealed.current.ids])];
          const checked = restoreCheckedDomains(ids, ROLE_DOMAIN_KEYS);
          // The same answer again keeps the same values: no list is narrowed anew by it.
          setDomains((held) => (sameMembers(held, ids) ? held : ids));
          setCheckedDomains((held) => (sameMembers([...held], [...checked]) ? held : checked));
        }
      })
      .catch(() => {})
      .finally(() => {
        if (!stale) setAnsweredFor(roleSetKey);
      });
    return () => {
      stale = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- keyed by the role SET (the joined ids), not the array identity, so the fetch does not re-run on every render
  }, [roleIds, namedDomains, reread]);

  const roleSelection = selectionActions(ROLE_DOMAIN_KEYS, setDomains, setCheckedDomains);
  const ensureDomainChecked = (id: string) => {
    if (id) revealed.current.ids.add(id);
    roleSelection.ensure(id);
  };
  const bringDomains = (ids: readonly string[]) =>
    roleSelection.bring(ids.filter((d) => domains.includes(d) && !checkedDomains.has(d)));
  const selectDomains = (ids: readonly string[]) => roleSelection.replace(domains, ids);
  const productSelection = selectionActions(
    PRODUCT_DOMAIN_KEYS,
    setProductDomainList,
    setCheckedProductDomains,
  );

  // The page hands over the domains of the products it lists each time they change; the saved
  // product selection is restored against them as the role's is against the role's domains.
  const setProductDomains = useCallback((ids: string[]) => {
    setProductDomainList(ids);
    setCheckedProductDomains(restoreCheckedDomains(ids, PRODUCT_DOMAIN_KEYS));
  }, []);

  /** `value`, which holds only under the server's domain mode: the failure where that was not read. */
  function underMode<T>(value: T): T {
    if (modeFailure !== null) throw modeFailure.error;
    return value;
  }

  // Read when a page takes them, not here: this provider stands around the navbar and the org and
  // account menus too, which a failed read must leave usable.
  return (
    <DomainFilterContext.Provider
      value={{
        domains,
        setDomains,
        domainModeFailed: modeFailure !== null,
        selectedDomain,
        setSelectedDomain,
        get checkedDomains() {
          return underMode(checkedDomains);
        },
        toggleDomain: roleSelection.toggle,
        ensureDomainChecked,
        bringDomains,
        selectDomains,
        get domainsEnabled() {
          return underMode(domainsEnabled);
        },
        domainsPending,
        productDomains,
        setProductDomains,
        get checkedProductDomains() {
          return underMode(checkedProductDomains);
        },
        toggleProductDomain: productSelection.toggle,
        ensureProductDomainChecked: productSelection.ensure,
        domainMenuOpen,
        setDomainMenuOpen,
      }}
    >
      {children}
    </DomainFilterContext.Provider>
  );
}

export function useDomainFilter() {
  return useContext(DomainFilterContext);
}
