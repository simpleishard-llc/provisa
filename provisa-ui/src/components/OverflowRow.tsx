// Copyright (c) 2026 Kenneth Stott
// Canary: bddbaa56-05b8-4e42-a0a4-50ef1f5ae180
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The one overflow of a row of buttons (REQ-2277): the row never wraps. When it is too narrow for
// every button, the buttons move from the end, in order, into a (...) menu at the row's end, and
// come back one at a time as it widens. A page header's commands (PageActions), a detail panel
// head's actions (PanelActions) and an object's Query it links (QueryIt) are drawn by it; none has
// an overflow of its own.

import {
  Fragment,
  useLayoutEffect,
  useRef,
  useState,
  type CSSProperties,
  type MouseEvent,
  type ReactNode,
} from "react";
import {
  ActionIcon,
  Combobox,
  MantineThemeProvider,
  Menu,
  Popover,
  Stack,
  createTheme,
} from "@mantine/core";
import { Ellipsis } from "lucide-react";
import { useTranslation } from "react-i18next";

/** Inside the (...) menu a button's own menu or picker opens in place, not in a portal: the outer
 * menu then reads a click in it as a click inside, and stays open for it. */
const IN_MENU = createTheme({
  components: {
    Menu: Menu.extend({ defaultProps: { withinPortal: false } }),
    Popover: Popover.extend({ defaultProps: { withinPortal: false } }),
    Combobox: Combobox.extend({ defaultProps: { withinPortal: false } }),
  },
});

/** One button of the row: as the row draws it, and as the (...) menu draws it. */
export interface OverflowItem {
  key: string;
  row: ReactNode;
  menu: ReactNode;
}

/** Whether `el` is wider than it is drawn: its content overflows it. */
const overflows = (el: HTMLElement): boolean => el.scrollWidth > el.clientWidth;

export function OverflowRow({
  items,
  measure,
  lead,
  moreSize = "lg",
  className,
  style,
  testId,
  moreTestId,
  menuTestId,
}: {
  items: readonly OverflowItem[];
  /** What overflows when the row is short of room: the element the row stands in (a page header,
   *  whose other tracks share its width), or the row itself (a row that fills its own line). */
  measure: "parent" | "row";
  /** Drawn first in the row and never moved into the menu (a heading). */
  lead?: ReactNode;
  /** The (...) button's size: a page header's, or a detail panel head's (its actions' height). */
  moreSize?: "lg" | number;
  className: string;
  style?: CSSProperties;
  testId: string;
  moreTestId: string;
  menuTestId: string;
}) {
  const { t } = useTranslation();
  const total = items.length;
  const rowRef = useRef<HTMLDivElement>(null);
  // How many buttons stand in the row, for the number of buttons the row now has: a row that
  // gains or loses a button lays itself out again from all of them.
  // `trying`: every button is tried in the row again, from a row that had some in the menu.
  const [fit, setFit] = useState({ total, shown: total, trying: false });
  const [opened, setOpened] = useState(false);
  // While the (...) menu is open, and through the click that closes it, no button leaves the menu:
  // a button moved out of it is drawn anew, and a click coming down on the one in the menu is lost
  // (the menu closes as the click comes down, and a browser draws that before the button has it).
  // The row may still move a button into the menu; it takes back what has room once released.
  const [releasing, setReleasing] = useState(false);
  const holding = opened || releasing;
  const relaying = fit.total !== total;
  const shown = relaying ? (holding ? Math.min(fit.shown, total) : total) : fit.shown;
  // The (...) stays the same button while the row tries itself out, not drawn when nothing is in
  // its menu: taken away and put back, it would be another button, and a press begun on the first
  // would be lost.
  const trying = fit.trying || (relaying && fit.shown < fit.total);
  // Set when the measured element grew: the row then tries one more button at a time until one
  // overflows.
  const growing = useRef(false);
  const lastWidth = useRef(0);
  /** Opens or closes the menu; closed, it holds what it had until the click closing it is done. */
  const toggle = (open: boolean) => {
    setOpened(open);
    if (open) return;
    setReleasing(true);
    window.setTimeout(() => setReleasing(false), 0);
  };

  // Measured before the first paint and after every render (a button appears, a label changes),
  // then again whenever the measured element changes size. Each pass moves one button at most, so
  // the row settles in a few passes before the paint.
  useLayoutEffect(() => {
    const row = rowRef.current;
    const measured = measure === "row" ? row : row?.parentElement;
    if (!row || !measured) return;
    const decide = () => {
      const width = measured.clientWidth;
      if (width > lastWidth.current) growing.current = true;
      lastWidth.current = width;
      if (overflows(measured)) {
        growing.current = false;
        if (shown > 0) setFit({ total, shown: shown - 1, trying: false });
        return;
      }
      // Held, the row stays as it is and tries once released: wider, or with a button more or
      // fewer, it is set to grow then.
      if (holding && shown < total && (growing.current || relaying)) {
        growing.current = true;
        if (relaying) setFit({ total, shown, trying: false });
        return;
      }
      if (growing.current && shown < total) {
        setFit({ total, shown: shown + 1, trying: shown + 1 === total });
        return;
      }
      growing.current = false;
      if (relaying || fit.trying) setFit({ total, shown, trying: false });
    };
    decide();
    const observer = new ResizeObserver(decide);
    observer.observe(measured);
    return () => observer.disconnect();
  });

  // A click on a button in the menu runs it and closes the menu. One that opens a menu or a popover
  // of its own (the button, or the wrapper it is anchored by, says so) keeps the outer one open for
  // it, and a popover's own buttons are the popover's. Read as the click comes down, before the
  // button has it: a panel's actions stop their click (it would open the list row they may stand
  // under), so it never comes back up.
  const closeOnCommand = (e: MouseEvent<HTMLDivElement>) => {
    const hit = (e.target as HTMLElement).closest("button, [role='menuitem'], a");
    if (hit !== null && hit.closest("[aria-haspopup], [role='dialog']") === null) toggle(false);
  };

  const hidden = items.slice(shown);
  return (
    <div className={className} style={style} ref={rowRef} data-testid={testId}>
      {lead}
      {items.slice(0, shown).map((item) => (
        <Fragment key={item.key}>{item.row}</Fragment>
      ))}
      {(hidden.length > 0 || trying) && (
        <Menu
          opened={opened}
          onChange={toggle}
          position="bottom-end"
          withinPortal
          keepMounted
          closeOnItemClick={false}
          transitionProps={{ duration: 0 }}
        >
          <Menu.Target>
            <ActionIcon
              variant="subtle"
              size={moreSize}
              display={hidden.length > 0 ? undefined : "none"}
              aria-label={t("pageActions.more")}
              data-testid={moreTestId}
            >
              <Ellipsis size={18} aria-hidden />
            </ActionIcon>
          </Menu.Target>
          <Menu.Dropdown data-testid={menuTestId} onClickCapture={closeOnCommand}>
            <MantineThemeProvider theme={IN_MENU}>
              <Stack gap="sm" p={4} align="flex-start">
                {hidden.map((item) => (
                  <Fragment key={item.key}>{item.menu}</Fragment>
                ))}
              </Stack>
            </MantineThemeProvider>
          </Menu.Dropdown>
        </Menu>
      )}
    </div>
  );
}
