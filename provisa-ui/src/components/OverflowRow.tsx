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
  const [fit, setFit] = useState<{ total: number; shown: number }>({ total, shown: total });
  const shown = fit.total === total ? fit.shown : total;
  // Set when the measured element grew: the row then tries one more button at a time until one
  // overflows.
  const growing = useRef(false);
  const lastWidth = useRef(0);
  const [opened, setOpened] = useState(false);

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
        if (shown > 0) setFit({ total, shown: shown - 1 });
      } else if (growing.current) {
        if (shown < total) setFit({ total, shown: shown + 1 });
        else growing.current = false;
      } else if (fit.total !== total) {
        setFit({ total, shown });
      }
    };
    decide();
    const observer = new ResizeObserver(decide);
    observer.observe(measured);
    return () => observer.disconnect();
  });

  // A click on a button in the menu runs it and closes the menu; one that opens a menu of its own
  // keeps the outer one open for it.
  const closeOnCommand = (e: MouseEvent<HTMLDivElement>) => {
    const hit = (e.target as HTMLElement).closest("button, [role='menuitem'], a");
    if (hit !== null && !hit.hasAttribute("aria-haspopup")) setOpened(false);
  };

  const hidden = items.slice(shown);
  return (
    <div className={className} style={style} ref={rowRef} data-testid={testId}>
      {lead}
      {items.slice(0, shown).map((item) => (
        <Fragment key={item.key}>{item.row}</Fragment>
      ))}
      {hidden.length > 0 && (
        <Menu
          opened={opened}
          onChange={setOpened}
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
              aria-label={t("pageActions.more")}
              data-testid={moreTestId}
            >
              <Ellipsis size={18} aria-hidden />
            </ActionIcon>
          </Menu.Target>
          <Menu.Dropdown data-testid={menuTestId} onClick={closeOnCommand}>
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
