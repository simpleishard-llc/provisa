// Copyright (c) 2026 Kenneth Stott
// Canary: 5f1c2b90-3a44-4b0e-9a7d-2c6f1b8e40d1
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277, REQ-2259, REQ-1559: the second level of navigation, the open section's pages in a list
// down the left side, one component for Data, Security, Explore, Context and Admin. The entries, the
// rights gating them and the commercial/installed filtering are NAV_GROUPS', so no page appears here
// that the person may not open. The width is the section's (NavGroup.list), never a page's, until
// the person widens or narrows the rail: from then on one remembered width for every section
// (REQ-1559, ONE WIDTH FOR THE RAIL), saved per control plane and org (REQ-2008).

import type { ReactNode } from "react";
import { Fragment, useState } from "react";
import { NavLink, useLocation } from "react-router-dom";
import { ActionIcon } from "@mantine/core";
import { ChevronsLeft, ChevronsRight } from "lucide-react";
import { useTranslation } from "react-i18next";
import { CapabilityGate } from "./CapabilityGate";
import { RoutePageHelp } from "./RoutePageHelp";
import { Tip } from "./Tip";
import { useAuth } from "../context/AuthContext";
import { RegionReadableGate } from "./admin/RegionReadableGate";
import { SandboxReadableGate } from "./admin/SandboxReadableGate";
import { readCollapsibleStates, writeCollapsibleState } from "./collapsible/collapsibleState";
import { useRegionChoices } from "../hooks/useRegionQueries";
import { isDemoSandbox } from "../api/demoSandbox";
import {
  isDemonstrated,
  meetsRequirement,
  type CapabilityRequirement,
} from "../lib/capabilities";
import { NAV_GROUPS, activeGroupId, type DropdownItem, type NavGroup } from "./navGroups";

/** The kept states' group the rail is under. */
const SECTION_LISTS = "section-lists";
/** The rail's one kept state: whether it is at its full width, the same in every section. */
const RAIL = "rail";

/** The entry behind the gate its rights ask for. */
function EntryGate({ item, children }: { item: DropdownItem; children: ReactNode }) {
  if (item.regionsCapability) {
    return (
      <RegionReadableGate requirement={item} regionsCapability={item.regionsCapability} navigable>
        {children}
      </RegionReadableGate>
    );
  }
  if (item.sandboxReadable && item.capability !== null) {
    return (
      <SandboxReadableGate
        capability={item.capability}
        andCapability={item.andCapability}
        navigable
      >
        {children}
      </SandboxReadableGate>
    );
  }
  return (
    <CapabilityGate
      capability={item.capability}
      orCapability={item.orCapability}
      anyOf={item.anyOf}
      andCapability={item.andCapability}
      orAllOf={item.orAllOf}
      navigable
    >
      {children}
    </CapabilityGate>
  );
}

/**
 * REQ-1559: whether the entry's gate (EntryGate) draws it for this reader, so a divider stands only
 * between runs that each show an entry. It answers as each gate does: CapabilityGate draws nothing
 * while the rights load, and draws a held or demonstrated right; RegionReadableGate draws nothing
 * while the regions load; SandboxReadableGate draws everything in a demo sandbox.
 */
function useEntryShown(): (item: DropdownItem) => boolean {
  const { loading, capabilities, demonstrated, activeOrgId } = useAuth();
  const regionChoices = useRegionChoices();
  const capabilityGate = (req: CapabilityRequirement) =>
    !loading &&
    (meetsRequirement(capabilities, req) ||
      (req.capability !== null && isDemonstrated(demonstrated, req)));
  return (item) => {
    if (item.comingSoon) return true;
    if (item.regionsCapability) {
      if (regionChoices.loading) return false;
      const hasRegions = regionChoices.regions.length > 0;
      if (hasRegions && (isDemoSandbox(activeOrgId) || meetsRequirement(capabilities, item))) {
        return true;
      }
      return capabilityGate(hasRegions ? { capability: item.regionsCapability } : item);
    }
    if (item.sandboxReadable && item.capability !== null) {
      if (isDemoSandbox(activeOrgId)) return true;
      return capabilityGate({ capability: item.capability, andCapability: item.andCapability });
    }
    return capabilityGate(item);
  };
}

function Entry({ item, narrow }: { item: DropdownItem; narrow: boolean }) {
  const { t } = useTranslation();
  const name = t(item.labelKey);
  if (item.comingSoon) {
    return (
      <span className="section-nav__coming-soon">{t("navBar.comingSoon", { label: name })}</span>
    );
  }
  const shown = narrow && item.shortLabelKey ? t(item.shortLabelKey) : name;
  const Icon = item.icon;
  const link = (
    <NavLink to={item.to} data-tour={item.tour} aria-label={shown === name ? undefined : name}>
      <Icon size={narrow ? 18 : 16} aria-hidden />
      <span className="section-nav__name">{shown}</span>
    </NavLink>
  );
  return (
    <EntryGate item={item}>
      {shown === name ? (
        link
      ) : (
        <Tip text={name} named position="right">
          {link}
        </Tip>
      )}
    </EntryGate>
  );
}

/** The entries in their order, those next to each other in one cluster together; a divider
 *  (REQ-1559) starts a new run too. */
function clusters(items: DropdownItem[]): { cluster?: string; items: DropdownItem[] }[] {
  const out: { cluster?: string; items: DropdownItem[] }[] = [];
  for (const item of items) {
    const last = out.at(-1);
    if (last && !item.divider && last.cluster === item.cluster) last.items.push(item);
    else out.push({ cluster: item.cluster, items: [item] });
  }
  return out;
}

function SectionList({ group }: { group: NavGroup }) {
  const { t } = useTranslation();
  const { billing } = useAuth();
  // REQ-1922: a connected region exists only where the platform declares regions.
  const regionsDeclared = useRegionChoices().connected !== null;
  const shown = useEntryShown();
  const [full, setFull] = useState(
    // REQ-1559: the section's own width holds only until the reader has chosen one.
    () => readCollapsibleStates()[SECTION_LISTS]?.[RAIL] ?? group.list === "full",
  );
  const setWidth = (next: boolean) => {
    setFull(next);
    writeCollapsibleState(SECTION_LISTS, { [RAIL]: next });
  };
  const items = group.items.filter(
    (item) =>
      !(item.commercial && !billing) &&
      !(item.installedOnly && billing) &&
      !(item.regionsOnly && !regionsDeclared),
  );
  const runs = clusters(items).filter((run) => run.items.some(shown));
  const widthLabel = t(full ? "navBar.listNarrow" : "navBar.listWiden");
  const WidthIcon = full ? ChevronsLeft : ChevronsRight;

  return (
    <nav
      className="section-nav vertical-nav"
      data-testid="section-nav"
      data-section={group.id}
      data-width={full ? "full" : "narrow"}
      aria-label={t(group.labelKey)}
    >
      <div className="section-nav__pages">
        {/* REQ-1559: a run with no entry the reader sees is left out, so no divider leads, ends
            or doubles. */}
        {runs.map(({ cluster, items: entries }, i) => (
          <Fragment key={entries[0].to}>
            {/* Between two runs of pages, in both widths (REQ-1559, REQ-2277). */}
            {i > 0 && <hr className="section-nav__divider" />}
            <div
              className="section-nav__cluster"
              role={cluster ? "group" : undefined}
              aria-label={cluster ? t(cluster) : undefined}
            >
              {cluster && full && (
                <span className="section-nav__heading" aria-hidden>
                  {t(cluster)}
                </span>
              )}
              {entries.map((item) => (
                <Entry key={item.to} item={item} narrow={!full} />
              ))}
            </div>
          </Fragment>
        ))}
      </div>
      <div className="section-nav__foot">
        {/* REQ-2277 rule 8: a work surface with no PageTitle carries its (?) here. */}
        <RoutePageHelp placement="list" />
        <Tip text={widthLabel} named position="right">
          <ActionIcon
            variant="subtle"
            color="gray"
            aria-label={widthLabel}
            data-testid="section-nav-width"
            onClick={() => setWidth(!full)}
          >
            <WidthIcon size={16} className="section-nav__width-icon" aria-hidden />
          </ActionIcon>
        </Tip>
      </div>
    </nav>
  );
}

/** The list of the section the route is in. A page in no section (Products, Billing) has none. */
export function SectionNav() {
  const { pathname } = useLocation();
  const group = NAV_GROUPS.find((g) => g.id === activeGroupId(pathname));
  if (!group || group.items.length < 2) return null;
  return <SectionList key={group.id} group={group} />;
}
