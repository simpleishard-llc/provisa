// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 3ee79687-c2ab-4ead-9c0b-31236aa545f4
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2141 (amended 2026-12-07, CLASSES AND PROPERTIES SHOWN): a Class's or Property's role in the
// term list, an icon that opens a card of its Properties and Classes. It opens on hover and on
// keyboard focus and stays open while the pointer is over the icon or the card; a click, Enter or
// Space pins it and moves the focus into it; Escape closes it and gives the focus back.
//
// The list has one icon a row, so nothing floats until a card is open (Tip.tsx says why), and what
// the card lists is read only then.

import { useEffect, useRef, useState, type KeyboardEvent, type RefObject } from "react";
import { useTranslation } from "react-i18next";
import { Popover, Stack, Text, UnstyledButton } from "@mantine/core";
import type { LucideIcon } from "lucide-react";
import { TIP_MAX_WIDTH, TIP_OPEN_DELAY_MS } from "../Tip";
import { tabLeaves } from "../keepFocusIn";
import { useStayOpen } from "../useStayOpen";
import { TermClassLists, type ListedRole } from "./TermClassLists";
import "./term-role-card.css";

export function TermRoleCard({
  termId,
  role,
  icon: Icon,
  colour,
  testId,
}: {
  termId: number;
  role: ListedRole;
  icon: LucideIcon;
  colour: string;
  testId: string;
}) {
  const { t } = useTranslation();
  const { opened, pinned, open, closeSoon, set } = useStayOpen();
  const button = useRef<HTMLButtonElement>(null);
  // The card was pinned: it takes the focus once it is drawn.
  const [entered, setEntered] = useState(0);
  // The focus came back from the card: that focus does not open it again.
  const returning = useRef(false);
  const giveBack = {
    focus: () => {
      returning.current = true;
      button.current?.focus();
      returning.current = false;
    },
  };
  const word = t(`glossaryTab.role_${role}`);
  return (
    <span className="term-role-card">
      <UnstyledButton
        ref={button}
        aria-label={word}
        aria-haspopup="dialog"
        aria-expanded={opened}
        data-testid={testId}
        data-role={role}
        className="term-role-card__icon"
        style={{ color: `var(--mantine-color-${colour}-6)` }}
        // The icon is in a row that opens its term: pressing it opens the card instead.
        onClick={(e) => {
          e.stopPropagation();
          if (opened && pinned.current) set(false);
          else {
            set(true);
            setEntered((n) => n + 1);
          }
        }}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") e.stopPropagation();
        }}
        onMouseEnter={() => open(opened ? 0 : TIP_OPEN_DELAY_MS)}
        onMouseLeave={closeSoon}
        onFocus={(e) => {
          if (!returning.current && e.currentTarget.matches(":focus-visible")) open();
        }}
        onBlur={closeSoon}
      >
        <Icon size={16} aria-hidden />
      </UnstyledButton>
      {opened && (
        <OpenCard
          termId={termId}
          role={role}
          title={word}
          testId={`${testId}-card`}
          entered={entered}
          button={button}
          giveBack={giveBack}
          onEnter={() => open()}
          onLeave={closeSoon}
          onClose={() => set(false)}
        />
      )}
    </span>
  );
}

function OpenCard({
  termId,
  role,
  title,
  testId,
  entered,
  button,
  giveBack,
  onEnter,
  onLeave,
  onClose,
}: {
  termId: number;
  role: ListedRole;
  title: string;
  testId: string;
  /** Counts the presses that pinned it: each moves the focus into the card. */
  entered: number;
  button: RefObject<HTMLButtonElement | null>;
  giveBack: { focus: () => void };
  onEnter: () => void;
  onLeave: () => void;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const [card, setCard] = useState<HTMLDivElement | null>(null);
  const seen = useRef(0);
  useEffect(() => {
    if (card === null || entered === seen.current) return;
    seen.current = entered;
    card.focus({ preventScroll: true });
  }, [card, entered]);
  const latest = useRef({ giveBack, onClose });
  useEffect(() => {
    latest.current = { giveBack, onClose };
  });
  useEffect(() => {
    if (card === null) return;
    // Escape closes the card first, and not the panel or dialog behind it.
    const onKey = (e: globalThis.KeyboardEvent) => {
      if (e.key !== "Escape") return;
      e.stopPropagation();
      if (card.contains(document.activeElement)) latest.current.giveBack.focus();
      latest.current.onClose();
    };
    const onDown = (e: PointerEvent) => {
      const at = e.target as Node;
      if (!card.contains(at) && !button.current?.contains(at)) latest.current.onClose();
    };
    window.addEventListener("keydown", onKey, true);
    window.addEventListener("pointerdown", onDown, true);
    return () => {
      window.removeEventListener("keydown", onKey, true);
      window.removeEventListener("pointerdown", onDown, true);
    };
  }, [card, button]);
  return (
    <Popover
      opened
      position="bottom-start"
      width={TIP_MAX_WIDTH}
      withArrow
      shadow="md"
      closeOnEscape={false}
      closeOnClickOutside={false}
    >
      <Popover.Target>
        <span className="term-role-card__anchor" />
      </Popover.Target>
      <Popover.Dropdown
        ref={setCard}
        tabIndex={-1}
        aria-label={title}
        data-testid={testId}
        className="term-role-card__card"
        onMouseEnter={onEnter}
        onMouseLeave={onLeave}
        // React hands the card's events to the row the icon is in: a press here opens no row.
        onClick={(e) => e.stopPropagation()}
        onKeyDown={(e: KeyboardEvent<HTMLDivElement>) => {
          e.stopPropagation();
          if (tabLeaves(e, giveBack)) onClose();
        }}
      >
        <Stack gap="xs">
          <div>
            <Text size="sm" fw={600}>
              {title}
            </Text>
            <Text size="xs" c="dimmed">
              {t(`glossaryTab.roleHelp_${role}`)}
            </Text>
          </div>
          <TermClassLists termId={termId} role={role} card testId={testId} />
        </Stack>
      </Popover.Dropdown>
    </Popover>
  );
}
