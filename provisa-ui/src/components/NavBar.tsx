// Copyright (c) 2026 Kenneth Stott
// Canary: bd13514a-c705-475b-bf21-997c34eaaab5
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { Fragment, useEffect, useLayoutEffect, useRef, useState } from "react";
import { NavLink, useLocation, useNavigate } from "react-router-dom";
import { User, Compass, ChevronDown } from "lucide-react";
import { ActionIcon, Badge, Button, Divider, Menu, Stack, Text } from "@mantine/core";
import { LicenseBadge } from "./LicenseBadge";
import { ModalLayout } from "./modal/ModalLayout";
import { useDialogParam } from "./modal/useDialogParam";
import { useTranslation } from "react-i18next";
import { FormFooter } from "./form/FormLayout";
import { BrandMark } from "./BrandMark";
import { CapabilityGate } from "./CapabilityGate";
import { useTour } from "../tour/useTour";
import { RoleSelector } from "./RoleSelector";
import { OrgSwitcher } from "./OrgSwitcher";
import { DataAddressSwitcher } from "./DataAddressSwitcher";
import { EnvSwitcher } from "./EnvSwitcher";
import { ColorSchemeToggle } from "../theme/ColorSchemeToggle";
import { UserProfileModal } from "./UserProfileModal";
import { FavoritesModal } from "./FavoritesModal";
import { WhatsNewModal } from "./WhatsNewModal";
import { RELEASE_NOTES } from "../lib/releaseNotes";
import { useDomainFilter } from "../context/DomainFilterContext";
import { NavBarDomainList } from "./NavBarDomainList";
import { hidesSystemDomains } from "./systemDomainsHidden";
import { isInternalDomain } from "../lib/internalDomains";
import { useTechnicalScope } from "../hooks/useTagQueries";
import { useAuth } from "../context/AuthContext";
import { signOut } from "../lib/session";
import { deleteSandboxAccount } from "../api/admin";
import { notifications } from "@mantine/notifications";
import {
  NAV_BAR,
  NAV_GROUPS,
  activeGroupId,
  barEntryTarget,
  entryItem,
  writeLastSubnav,
} from "./navGroups";
import { Tip } from "./Tip";
import { docsAnchorProps } from "./docsTarget";
import { measureSingleRow, nextNavbarRows } from "./navbarRows";

export function NavBar() {
  const { t } = useTranslation();
  const location = useLocation();
  const navigate = useNavigate();
  const domainFilter = useDomainFilter();
  const {
    domains: roleDomains,
    toggleDomain: toggleRoleDomain,
    productDomains,
    toggleProductDomain,
    domainMenuOpen,
    setDomainMenuOpen,
  } = domainFilter;
  const { displayName, email, devMode, authEnabled, capabilities, billing, activeOrgId } =
    useAuth();
  const {
    startTour,
    canResume,
    coreSeen,
    status: tourStatus,
    available: tourAvailable,
  } = useTour();
  // REQ-1945: a part-way core tour resumes; once the core tour has been seen the button opens the
  // Deep Dives menu.
  const tourLabel = canResume
    ? t("navBar.tourResume")
    : coreSeen
      ? t("navBar.tourMenu")
      : t("navBar.tourStart");
  // REQ-2277 rule 4: the viewer's own profile is an object's detail, so it has a deep link,
  // `?account=open`, on any page.
  const account = useDialogParam("account");
  // REQ-2425: Favorites, the person's own from the server: `?favorites=open`, on any page.
  const favorites = useDialogParam("favorites");
  const [whatsNewOpen, setWhatsNewOpen] = useState(false);
  const [showUpgradeModal, setShowUpgradeModal] = useState(false);
  const navRef = useRef<HTMLElement>(null);
  // One tree at either width: the rows are a class, so switching never remounts a picker (the
  // Env picker would fetch again).
  const [rows, setRows] = useState(false);

  // Measured before the first paint and after every render (a route shows the Domains picker, a
  // locale changes every label), then again whenever the bar or anything in it changes size (the
  // window, a picker's label arriving).
  useLayoutEffect(() => {
    const nav = navRef.current;
    if (!nav) return;
    const decide = () => {
      const { required, available } = measureSingleRow(nav);
      setRows((current) => nextNavbarRows(current, required, available));
    };
    decide();
    const observer = new ResizeObserver(decide);
    observer.observe(nav);
    nav
      .querySelectorAll(".navbar-brand, .navbar-links, .navbar-org, .navbar-role > *")
      .forEach((el) => observer.observe(el));
    return () => observer.disconnect();
  });

  const routeGroup = activeGroupId(location.pathname);
  const adminGroup = NAV_GROUPS.find((g) => g.id === "admin");
  const adminEntry = adminGroup ? entryItem(adminGroup, capabilities, billing) : undefined;

  // Remember the page the route landed on, per group, for later restore
  useEffect(() => {
    const group = NAV_GROUPS.find((g) => g.id === routeGroup);
    const item = group?.items.find(
      (i) =>
        !i.comingSoon && (location.pathname === i.to || location.pathname.startsWith(i.to + "/")),
    );
    if (group && item) writeLastSubnav(group.id, item.to);
  }, [location.pathname, routeGroup]);

  async function handleLogout() {
    // Only show upgrade modal for sandbox trial users, not for control-plane roles (platform_admin)
    const isControlPlane = capabilities?.some((cap) => cap === "cross_org");
    console.log(
      "[logout] activeOrgId=%s isControlPlane=%s capabilities=%o",
      activeOrgId,
      isControlPlane,
      capabilities,
    );
    if (activeOrgId === "sandbox" && !isControlPlane) {
      setShowUpgradeModal(true);
    } else {
      await signOut();
    }
  }

  async function proceedWithLogout() {
    // REQ-1931: delete the Firebase Auth account before it signs itself out — the modal says the
    // account is deleted on logout, so this must happen first, while the caller can still
    // authenticate the request. Environment/schema cleanup happens separately, server-side, via
    // cascade delete on TTL expiry.
    setShowUpgradeModal(false);
    try {
      await deleteSandboxAccount();
    } catch (e) {
      notifications.show({ color: "red", message: (e as Error).message });
    }
    await signOut();
  }

  // Every route whose content the domain selection narrows. A page that READS the filter must
  // offer it here, or it obeys a narrowing the reader cannot see or undo from where they are.
  const onDomainFilteredPage =
    location.pathname === "/tables" ||
    location.pathname === "/views" ||
    location.pathname === "/commands" ||
    location.pathname === "/lineage" ||
    location.pathname === "/relationships" ||
    location.pathname.startsWith("/security") ||
    location.pathname === "/schema" ||
    location.pathname === "/query" ||
    location.pathname === "/graph" ||
    location.pathname === "/sparql" ||
    location.pathname === "/sql" ||
    location.pathname === "/grpc" ||
    location.pathname === "/jsonapi" ||
    location.pathname === "/odata" ||
    location.pathname === "/openapi" ||
    // REQ-1591: the glossary list is narrowed by the same selection, and its create modal makes a
    // term's domains from it.
    location.pathname === "/context/ontology" ||
    // REQ-2259, REQ-2281 (amended 2026-12-04): Context Health, the Glossary, Entities and Documents
    // have no domain filter of their own; they take this one. REQ-2282 (amended 2026-12-14): so does
    // Search.
    location.pathname === "/context/health" ||
    location.pathname === "/context/glossary" ||
    location.pathname === "/context/entities" ||
    location.pathname === "/context/documents" ||
    location.pathname === "/context/search" ||
    // REQ-1319 (amended 2026-12-04): a metric is shown when any of its derived domains is selected.
    location.pathname === "/metrics" ||
    location.pathname === "/context/metrics" ||
    // REQ-1659 (amended 2026-11-28): the Data Products list, over its own domains (below).
    location.pathname === "/data-products";

  // REQ-1659 (amended 2026-11-28): on the Data Products page the picker lists the domains of the
  // products offered, those outside the role included, with their own selection; every other
  // page lists the domains the active roles reach.
  const onProductsPage = location.pathname === "/data-products";
  // REQ-1375, REQ-2141 (amended 2026-12-08): a technical domain (meta, ontology and ops built in,
  // and any a person tagged technical) is not part of the ontology, so the Context pages' picker
  // offers none of them, and none until the server has said which they are; every other page keeps
  // the whole System group.
  const onContextPage = location.pathname.startsWith("/context/");
  const { technicalScope, loaded: technicalLoaded } = useTechnicalScope(onContextPage);
  // REQ-2277 (amended 2026-12-16): the Context pages that hide the system domains list no System
  // group either; Entities keeps it, its data being the Entities domain's.
  const systemHidden = hidesSystemDomains(location.pathname);
  const inOntology = (d: string) =>
    technicalLoaded &&
    !technicalScope.domains.includes(d) &&
    !(systemHidden && isInternalDomain(d));
  const offered = onProductsPage ? productDomains : roleDomains;
  const domains = onContextPage ? offered.filter(inOntology) : offered;
  // The domain mode could not be read: no menu, and each page the menu narrows says why. The bar is
  // outside the page's error boundary, so it takes neither the mode nor the checked sets then.
  const menuShown =
    !domainFilter.domainModeFailed &&
    domainFilter.domainsEnabled &&
    onDomainFilteredPage &&
    domains.length > 0;
  const checkedInMenu = () => {
    const checked = onProductsPage
      ? domainFilter.checkedProductDomains
      : domainFilter.checkedDomains;
    return onContextPage ? new Set([...checked].filter(inOntology)) : checked;
  };
  const toggleDomain = onProductsPage ? toggleProductDomain : toggleRoleDomain;

  function openGroup(id: string) {
    // Its pages are already listed at the left (SectionNav).
    if (routeGroup === id) return;
    // Navigate to the last-visited PERMITTED item in the group (or the first permitted one)
    const group = NAV_GROUPS.find((g) => g.id === id);
    const target = group ? entryItem(group, capabilities, billing) : undefined;
    if (target) navigate(target.to);
  }

  const pageLinks = (
    <div className="navbar-links">
      {/* The bar's entries, in NAV_BAR order — the same list the landing page walks. */}
      {NAV_BAR.map((entry) => {
        if (entry.kind === "link") {
          return (
            <CapabilityGate
              key={entry.to}
              capability={entry.capability}
              orCapability={entry.orCapability}
              anyOf={entry.anyOf}
              andCapability={entry.andCapability}
              orAllOf={entry.orAllOf}
            >
              {/* REQ-2259 (amended 2026-12-19): the divider between Context and Products sits
                  inside the link's gate, so it is hidden with the link. */}
              {entry.apart && (
                <Divider
                  orientation="vertical"
                  className="navbar-links-apart"
                  data-testid={`nav-apart-${entry.to.slice(1)}`}
                />
              )}
              <NavLink
                to={entry.to}
                data-tour={entry.tour}
                className={
                  entry.pages?.some((p) => p.to === location.pathname) ? "active" : undefined
                }
              >
                {t(entry.labelKey)}
              </NavLink>
            </CapabilityGate>
          );
        }
        const group = entry.group;
        // REQ-1351: a group whose every item is denied has nowhere to go, so it is not offered —
        // rendering it left a tab that swallowed the click and never navigated.
        if (barEntryTarget(entry, capabilities, billing) === undefined) return null;
        const isActive = routeGroup === group.id;
        return (
          <Fragment key={group.id}>
            {/* REQ-2259: Security is set apart at the far right, after a divider. */}
            {entry.apart && (
              <Divider
                orientation="vertical"
                className="navbar-links-apart navbar-links-far"
                data-testid={`nav-apart-${group.id}`}
              />
            )}
            <button
              type="button"
              data-tour={`nav-${group.id}`}
              data-testid={`nav-group-${group.id}`}
              className={`nav-group-label${isActive ? " nav-group-active" : ""}`}
              aria-expanded={isActive}
              aria-current={isActive ? "true" : undefined}
              onClick={() => openGroup(group.id)}
            >
              {t(group.labelKey)}
            </button>
          </Fragment>
        );
      })}
    </div>
  );

  const brand = (
    <div className="navbar-brand">
      <NavLink to="/" aria-label={t("navBar.home")}>
        <BrandMark className="navbar-brand-mark" />
        <span>{t("navBar.brand")}</span>
      </NavLink>
    </div>
  );

  // The org, the pickers and the icon actions: beside the links on one row, or row 1 with the logo
  // (App.css places them; the document order is the single row's).
  const controls = (
    <>
      <OrgSwitcher />
      <div className="navbar-role">
        {menuShown && (
          <div className="navbar-domain-wrapper">
            <Menu
              position="bottom-end"
              withinPortal
              transitionProps={{ duration: 0 }}
              opened={domainMenuOpen}
              onChange={setDomainMenuOpen}
            >
              <Menu.Target>
                <button
                  type="button"
                  className="navbar-domain-btn"
                  data-testid="navbar-domain-trigger"
                >
                  <span className="navbar-domain-label">
                    {t("navBar.domainsToggle", {
                      checked: checkedInMenu().size,
                      total: domains.length,
                    })}
                  </span>
                  <ChevronDown size={14} aria-hidden />
                </button>
              </Menu.Target>
              <Menu.Dropdown>
                <NavBarDomainList
                  domains={domains}
                  checkedDomains={checkedInMenu()}
                  onToggle={toggleDomain}
                  saves={false}
                />
              </Menu.Dropdown>
            </Menu>
          </div>
        )}
        <EnvSwitcher />
        <DataAddressSwitcher />
        <RoleSelector />
        <ColorSchemeToggle />
        {/* No launcher where the viewer's rights open none of the tour's pages — a button
            whose tour would be empty is worse than no button. */}
        {tourAvailable && (
          <Tip text={tourLabel} named>
            <ActionIcon
              variant="subtle"
              size="lg"
              aria-label={tourLabel}
              className="navbar-tour-btn"
              // The launch prefetch can run for seconds on a loaded machine; the button itself has
              // to show that the click landed, or it gets clicked again while the tour is starting.
              loading={tourStatus?.kind === "preparing"}
              onClick={() => startTour()}
            >
              <Compass size={16} aria-hidden />
            </ActionIcon>
          </Tip>
        )}
        <LicenseBadge />
        <div className="navbar-user-wrapper">
          <Menu position="bottom-end" withinPortal transitionProps={{ duration: 0 }}>
            <Menu.Target>
              <ActionIcon
                variant="subtle"
                size="lg"
                className="navbar-user-btn"
                aria-label={displayName ?? email ?? t("navBar.userMenu")}
                data-testid="navbar-user-trigger"
              >
                <User size={16} aria-hidden />
              </ActionIcon>
            </Menu.Target>
            <Menu.Dropdown>
              {(displayName || email) && (
                <Menu.Label>
                  {displayName && (
                    <Text size="sm" fw={600}>
                      {displayName}
                    </Text>
                  )}
                  {email && (
                    <Text size="xs" c="dimmed">
                      {email}
                    </Text>
                  )}
                  {devMode && (
                    <Badge mt="xs" size="xs" color="orange" variant="filled" autoContrast>
                      {t("navBar.dev")}
                    </Badge>
                  )}
                </Menu.Label>
              )}
              <Menu.Item onClick={() => account.open()}>{t("navBar.profile")}</Menu.Item>
              {/* REQ-2425: with sign-in off the server keeps the dev's favorites (amended
                  2026-12-21), so Favorites is offered either way. */}
              <Menu.Item onClick={() => favorites.open()} data-testid="navbar-favorites">
                {t("favorites.title")}
              </Menu.Item>
              {/* REQ-1327: no Settings entry. For an admin it opened the same page as Admin, so
                  Admin (below the divider) is the one way into administration. */}
              {/* REQ-1469: the plan, the running bill and the next charge are the org's
                  commercial relationship, not an operational setting, so they sit with the
                  account rather than under Admin. Shown only where the deployment mounts
                  /billing (`billing` on /auth/me) — the right exists in every deployment, the
                  routes do not — and only to the org right that owns the subscription. */}
              {billing && (
                <CapabilityGate capability="org_settings" navigable>
                  <Menu.Item
                    onClick={() => navigate("/admin/billing")}
                    data-testid="navbar-billing"
                  >
                    {t("navBar.itemBilling")}
                  </Menu.Item>
                </CapabilityGate>
              )}
              {/* The release this UI was built with, from the notes bundled with it. */}
              {RELEASE_NOTES && (
                <Menu.Item onClick={() => setWhatsNewOpen(true)} data-testid="navbar-whats-new">
                  {t("navBar.whatsNew")}
                </Menu.Item>
              )}
              {/* Admin and Docs sit below a divider, not in the top navigation. Admin is offered
                  to a caller holding an admin surface and opens the first one they hold; Docs is
                  open to everyone. */}
              <Menu.Divider data-testid="navbar-menu-divider" />
              {adminEntry && (
                <Menu.Item onClick={() => navigate(adminEntry.to)} data-testid="navbar-admin">
                  {t("navBar.groupAdmin")}
                </Menu.Item>
              )}
              {/* A new tab, as every docs link (components/DocsLink.tsx): a menu item draws its own
                  anchor, so it takes DocsLink's address, target and rel. */}
              <Menu.Item component="a" {...docsAnchorProps("/docs")} data-testid="navbar-docs">
                {t("navBar.docs")}
              </Menu.Item>
              {authEnabled && (
                <Menu.Item color="red" onClick={handleLogout}>
                  {t("navBar.logout")}
                </Menu.Item>
              )}
            </Menu.Dropdown>
          </Menu>
        </div>
      </div>
    </>
  );

  return (
    <>
      <nav className={rows ? "navbar navbar-rows" : "navbar"} ref={navRef}>
        {brand}
        {pageLinks}
        {controls}
      </nav>
      {account.value !== null && <UserProfileModal onClose={() => account.close()} />}
      {favorites.value !== null && <FavoritesModal onClose={() => favorites.close()} />}
      {RELEASE_NOTES && (
        <WhatsNewModal
          notes={RELEASE_NOTES}
          opened={whatsNewOpen}
          onClose={() => setWhatsNewOpen(false)}
        />
      )}
      <ModalLayout
        opened={showUpgradeModal}
        onClose={() => setShowUpgradeModal(false)}
        title={t("navBar.sandboxExitTitle")}
        centered
        size="sm"
      >
        <Stack gap="md">
          <Text size="sm">{t("navBar.sandboxExitDeleted")}</Text>
          <Text size="sm">{t("navBar.sandboxExitUpgrade")}</Text>
          {/* The dialog's action first, then the other, at the start of the line. */}
          <FormFooter
            action={
              // REQ-1931: an organization is created by a sign-in with no membership, which lands
              // on organization setup. So this does what Log Out does: the sandbox account is
              // deleted and the visitor signed out, and their next sign-in creates the org.
              <Button onClick={proceedWithLogout} data-testid="sandbox-exit-create-org">
                {t("navBar.sandboxExitCreateOrg")}
              </Button>
            }
          >
            <Button variant="default" onClick={proceedWithLogout} data-testid="sandbox-exit-logout">
              {t("navBar.sandboxExitLogOut")}
            </Button>
          </FormFooter>
        </Stack>
      </ModalLayout>
    </>
  );
}
