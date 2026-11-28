// Copyright (c) 2026 Kenneth Stott
// Canary: 3c9e1f57-8a2d-4b6e-a0f4-7d15c2e9b864
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// Maintainer 2026-11-28: every (?) ends with a "Read the documentation" link, opened in a new tab
// (DocsLink). A field's (?) is therefore a card the pointer can move onto, drawn as the page's own
// (?) is (PageHelp): its text, then the link to the docs section that explains the field.
// fieldHelpGuard.test.ts fails a (?) given no docs target, and a (?) drawn outside this file.

import type { KeyboardEvent, MouseEvent } from "react";
import { Popover, Stack, Text } from "@mantine/core";
import { CircleHelp } from "lucide-react";
import { DocsLink } from "../DocsLink";
import type { DocsTarget } from "../docsTarget";
import { useStayOpen } from "../useStayOpen";

/**
 * A field's (?): opens on hover and on keyboard focus, stays open while the pointer is over the
 * icon or the card, and a click (or Enter, Space, a touch) pins it open until Escape, a click
 * outside, or a second click. The card holds the help and a link to `docs`.
 *
 * The icon is named by the help itself (`role="img"`), so a reader hears the help where the icon
 * is. Pressing it never reaches what holds it: a label does not toggle its control, a section's
 * heading does not fold.
 */
export function FieldHelp({
  text,
  docs,
  ariaLabel,
  testId,
}: {
  text: string;
  /** The docs section that explains the field. Required by fieldHelpGuard.test.ts for every caller
   *  except those it lists as not yet given one; without it the card holds the text alone. */
  docs?: DocsTarget;
  /** The icon's name; the help itself when not given. */
  ariaLabel?: string;
  testId?: string;
}) {
  const { opened, pinned, open, closeSoon, set } = useStayOpen();
  const toggle = () => set(!(opened && pinned.current));
  return (
    <Popover
      opened={opened}
      onChange={set}
      position="top"
      width={340}
      withArrow
      shadow="md"
      closeOnEscape
      closeOnClickOutside
    >
      <Popover.Target>
        <span
          className="form-help"
          role="img"
          tabIndex={0}
          aria-label={ariaLabel ?? text}
          data-testid={testId}
          onClick={(e: MouseEvent) => {
            e.preventDefault();
            e.stopPropagation();
            toggle();
          }}
          onKeyDown={(e: KeyboardEvent) => {
            if (e.key === "Enter" || e.key === " ") {
              e.preventDefault();
              e.stopPropagation();
              toggle();
            } else if (e.key === "Escape") {
              // The library closes on Escape only from inside the card; the icon has focus here.
              if (opened) {
                e.stopPropagation();
                set(false);
              }
            } else if (e.key !== "Tab") e.stopPropagation();
          }}
          onMouseEnter={() => open()}
          onMouseLeave={closeSoon}
          onFocus={(e) => {
            // A click focuses too; only a focus the keyboard made opens it, so the click that
            // follows a press still toggles.
            if (e.currentTarget.matches(":focus-visible")) open();
          }}
          onBlur={closeSoon}
        >
          <CircleHelp size={14} aria-hidden />
        </span>
      </Popover.Target>
      <Popover.Dropdown
        data-testid={testId === undefined ? undefined : `${testId}-card`}
        onMouseEnter={() => open()}
        onMouseLeave={closeSoon}
        // The card is drawn at the end of the document, but React hands its events to the
        // components around the icon: a click on its link must not reach a label or a heading.
        onClick={(e) => e.stopPropagation()}
      >
        <Stack gap="xs">
          <Text size="xs">{text}</Text>
          {docs !== undefined && (
            <DocsLink
              target={docs}
              testId={testId === undefined ? "field-help-docs" : `${testId}-docs`}
            />
          )}
        </Stack>
      </Popover.Dropdown>
    </Popover>
  );
}
