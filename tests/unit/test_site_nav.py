# Copyright (c) 2026 Kenneth Stott
# Canary: 30cd17cb-081d-44dd-a398-b276e6152c7d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every page of the site carries the same primary navigation: the same links in the same order,
with the home page's own sections addressed in place and every other page's through "/"."""

from __future__ import annotations

import re
from pathlib import Path

_SITE = Path(__file__).resolve().parents[2] / "site"


def _links(page: Path) -> list[tuple[str, str]]:
    nav = re.search(
        r'<nav class="nav-links" aria-label="Primary">(.*?)</nav>', page.read_text(), re.S
    )
    assert nav, f"{page} has no primary nav"
    return re.findall(r'<a[^>]*href="([^"]+)"[^>]*>([^<]+)</a>', nav.group(1))


def _pages() -> list[Path]:
    pages = sorted(
        [
            *_SITE.glob("*.html"),
            *_SITE.glob("vs/*.html"),
            *_SITE.glob("why/*.html"),
            *_SITE.glob("start/*.html"),
        ]
    )
    assert len(pages) > 1
    return pages


def _as_from_elsewhere(href: str) -> str:
    return "/" + href if href.startswith("#") else href


def test_every_page_has_the_home_pages_navigation():
    home = [(_as_from_elsewhere(h), label) for h, label in _links(_SITE / "index.html")]
    for page in _pages():
        if page.name == "index.html" and page.parent == _SITE:
            continue
        assert _links(page) == home, page


def test_every_page_menu_has_contact_between_docs_and_download():
    """REQ-2286: the contact page is one click from the top of every page."""
    for page in _pages():
        links = _links(page)
        contact = links.index(("/contact", "Contact"))
        assert links[contact - 1] == ("/docs", "Docs"), page
        assert links[contact + 1][1] == "Download", page


def test_narrow_menu_keeps_contact_beside_download():
    """REQ-2286: the rule that empties the menu on a phone leaves Contact and Download."""
    css = (_SITE / "styles.css").read_text()
    hidden = re.search(
        r"@media \(max-width: 720px\) \{ \.nav-links a([^{]*)\{ display: none; \} \}", css
    )
    assert hidden, "styles.css has no narrow menu rule"
    assert set(re.findall(r":not\(\.([\w-]+)\)", hidden.group(1))) == {"nav-cta", "nav-contact"}
    for page in _pages():
        assert '<a class="nav-contact" href="/contact">Contact</a>' in page.read_text(), page


def test_home_hero_offers_the_founder_under_the_main_buttons():
    """REQ-2286: the home page offers a conversation without scrolling."""
    note = re.search(r'<p class="hero-note">(.*?)</p>', (_SITE / "index.html").read_text(), re.S)
    assert note, "home page has no hero note"
    assert note.group(1) == (
        'The demo needs no login. Questions? <a href="/contact">Talk to the founder</a>.'
    )


def _footer_links(page: Path) -> list[tuple[str, str]]:
    footer = re.search(
        r'<nav class="footer-links" aria-label="Footer">(.*?)</nav>', page.read_text(), re.S
    )
    assert footer, f"{page} has no footer nav"
    return re.findall(r'<a[^>]*href="([^"]+)"[^>]*>([^<]+)</a>', footer.group(1))


def test_every_page_footer_starts_with_contact_sales():
    """REQ-2286: Contact sales is the footer's first link, listed once."""
    for page in _pages():
        links = _footer_links(page)
        assert links[0] == ("/contact", "Contact sales"), page
        assert links.count(("/contact", "Contact sales")) == 1, page


def test_every_page_footer_links_the_data_fabric_page():
    """REQ-2388: /why/data-fabric is reached from every page's footer, beside data mesh."""
    for page in _pages():
        links = _footer_links(page)
        assert links.count(("/why/data-fabric", "Data fabric")) == 1, page
        fabric = links.index(("/why/data-fabric", "Data fabric"))
        assert links[fabric + 1] == ("/why/data-mesh", "Data mesh"), page


def test_home_why_section_links_the_data_fabric_page():
    """REQ-2388: the home page's why list links /why/data-fabric like the other why pages."""
    why = re.search(
        r'<section class="section" id="one-model">.*?<ul class="pain-list">(.*?)</ul>',
        (_SITE / "index.html").read_text(),
        re.S,
    )
    assert why, "home page has no why list"
    assert re.findall(r'href="([^"]+)"', why.group(1)).count("/why/data-fabric") == 1
