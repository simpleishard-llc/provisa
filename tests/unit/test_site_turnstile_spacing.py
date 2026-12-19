# Copyright (c) 2026 Kenneth Stott
# Canary: f5b45a64-e63e-43f4-ab62-259c59107342
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Cloudflare Turnstile widget on every site form is spaced from the field row above it
with the form's own vertical rhythm (the status line's top margin), never flush against it."""

from __future__ import annotations

import re
from pathlib import Path

_SITE = Path(__file__).resolve().parents[2] / "site"
_CSS = (_SITE / "styles.css").read_text()


def _rule(selector: str) -> str:
    match = re.search(r"(?m)^" + re.escape(selector) + r"\s*\{([^}]*)\}", _CSS)
    assert match, f"styles.css has no rule for {selector}"
    return match.group(1)


def _margin_top(selector: str) -> str:
    match = re.search(r"margin:\s*(\S+)", _rule(selector))
    assert match, f"{selector} sets no margin"
    return match.group(1)


def test_turnstile_gets_the_status_line_top_margin() -> None:
    assert _margin_top(".signup-status") != "0"
    assert _margin_top(".signup .cf-turnstile") == _margin_top(".signup-status")


def test_every_turnstile_sits_in_a_signup_form_without_inline_spacing() -> None:
    pages = [p for p in sorted(_SITE.glob("*.html")) if "cf-turnstile" in p.read_text()]
    assert {p.name for p in pages} >= {"index.html", "contact.html", "register.html"}
    for page in pages:
        text = page.read_text()
        for form in re.findall(r"<form\b[^>]*>.*?</form>", text, re.S):
            if 'class="cf-turnstile"' not in form:
                continue
            assert re.match(r'<form\b[^>]*class="signup"', form), page.name
            widget = re.search(r'<div class="cf-turnstile"[^>]*>', form)
            assert widget and "style=" not in widget.group(0), page.name
