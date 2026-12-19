// Copyright (c) 2026 Kenneth Stott
// Canary: cc3638d9-97e7-4b08-bc0f-5e069f0dd96c
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// One command of a page header's action row (PageActions): the control, what it does, and its
// documentation (maintainer 2026-11-28). In the row, hovering the control opens a card with the
// description and a "Read the documentation" link; the card stays open while the pointer is over the
// control or the card (useStayOpen, as the page's (?) does), so the link can be followed. Moved into the (...) menu, the control shows the same text and link
// beneath it. toolbarGuard fails a PageActions child that is not a PageCommand with a description
// and a docs target.

import { useEffect, useRef, type ReactNode } from "react";
import { Popover, Stack, Text } from "@mantine/core";
import { DocsLink } from "./DocsLink";
import type { DocsTarget } from "./docsTarget";
import { TIP_MAX_WIDTH, TIP_OPEN_DELAY_MS } from "./Tip";
import { useStayOpen } from "./useStayOpen";
import { registerPageCommand } from "./palette/pageCommands";

/** REQ-2277 rule 14: the command, while mounted, is offered by the command palette; running it
 * there presses its control. Returns the ref of the element holding the control. */
function usePaletteCommand<T extends HTMLElement>(description: string) {
  const ref = useRef<T>(null);
  useEffect(() => {
    const element = ref.current;
    if (element === null) throw new Error("a PageCommand registers once its element is drawn");
    return registerPageCommand(description, element);
  }, [description]);
  return ref;
}

export interface PageCommandProps {
  /** What the command does: one plain sentence, translated. */
  description: string;
  /** The documentation of what the command does. */
  docs: DocsTarget;
  /** The command's control (a button, a split button, a menu). */
  children: ReactNode;
  /** Set by PageActions for a command it has moved into its (...) menu. */
  inMenu?: boolean;
}

export function PageCommand({ description, docs, children, inMenu = false }: PageCommandProps) {
  if (inMenu) {
    return (
      <InMenu description={description} docs={docs}>
        {children}
      </InMenu>
    );
  }
  return (
    <InRow description={description} docs={docs}>
      {children}
    </InRow>
  );
}

function InMenu({ description, docs, children }: Omit<PageCommandProps, "inMenu">) {
  const control = usePaletteCommand<HTMLDivElement>(description);
  return (
    <Stack gap={4} maw={TIP_MAX_WIDTH} className="page-command" data-testid="page-command">
      <div ref={control}>{children}</div>
      <Text size="xs" c="dimmed" data-testid="page-command-description">
        {description}
      </Text>
      <DocsLink target={docs} testId="page-command-docs" />
    </Stack>
  );
}

/** A command's own menu is open: its target (the control's chevron) says so through Mantine's data-expanded. */
function menuOpen(row: HTMLElement): boolean {
  return row.querySelector("[data-expanded]") !== null;
}

function InRow({ description, docs, children }: Omit<PageCommandProps, "inMenu">) {
  const { opened, open, closeSoon, set } = useStayOpen();
  const control = usePaletteCommand<HTMLSpanElement>(description);
  return (
    <Popover
      opened={opened}
      onChange={set}
      position="bottom-end"
      width={TIP_MAX_WIDTH}
      withArrow
      shadow="md"
      closeOnEscape
      closeOnClickOutside
    >
      <Popover.Target>
        <span
          ref={control}
          className="page-command"
          data-testid="page-command"
          // A pointer crossing the row opens nothing; one that rests on the command does. While the
          // command's own menu is open the card stays closed: it would cover the menu's items. The
          // menu is a portal, so a pointer entering it also enters this span in React's tree; that
          // (an event target outside the span's DOM) opens nothing either.
          onMouseEnter={(e) => {
            if (menuOpen(e.currentTarget) || !e.currentTarget.contains(e.target as Node)) return;
            open(TIP_OPEN_DELAY_MS);
          }}
          onMouseLeave={closeSoon}
          // Pressing the command runs it (or opens its own menu): the card gives way.
          onClickCapture={() => set(false)}
          onFocus={(e) => {
            if (menuOpen(e.currentTarget)) return;
            if ((e.target as HTMLElement).matches(":focus-visible")) open();
          }}
          onBlur={closeSoon}
        >
          {children}
        </span>
      </Popover.Target>
      <Popover.Dropdown
        data-testid="page-command-card"
        onMouseEnter={() => open()}
        onMouseLeave={closeSoon}
      >
        <Stack gap="xs">
          <Text size="xs" data-testid="page-command-description">
            {description}
          </Text>
          <DocsLink target={docs} testId="page-command-docs" />
        </Stack>
      </Popover.Dropdown>
    </Popover>
  );
}
